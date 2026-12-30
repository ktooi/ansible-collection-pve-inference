"""Build an explicit deployment plan before changing a chonk.cpp guest."""

from collections.abc import Mapping
from ipaddress import IPv4Address
import re

from ansible.errors import AnsibleFilterError


FAMILIES = ("nemochonk", "qwen4-moe", "deepseek-moe", "glm-loop", "mixtral", "generic")
OPTIONS = {"gpu_index", "port", "bind_host", "context", "parallel", "ubatch", "cache_mib", "vram_tier",
           "shared_experts", "vram_budget_mib"}
MODEL_KEYS = {"model", "model_dir", "model_family", "mirror_url", "draft", "shards", "host_table"}


def require(condition, message):
    if not condition:
        raise AnsibleFilterError("chonk.cpp: " + message)


def match(value, pattern):
    return isinstance(value, str) and re.fullmatch(pattern, value)


def number(value, minimum, maximum=None):
    return isinstance(value, int) and not isinstance(value, bool) and value >= minimum and (
        maximum is None or value <= maximum)


def files_for(source, verify, family):
    model = source.get("model")
    shards = source.get("shards", [])
    table = source.get("host_table")
    draft = source.get("draft")
    require(isinstance(shards, list), "shards must be a list of the remaining GGUF parts.")
    files = [model, *shards]
    if table is not None:
        require(family == "qwen4-moe" and not shards, "host_table requires qwen4-moe without additional shards.")
        files.append(table)
    if draft is not None:
        files.append(draft)
    for item in files:
        suffix = r"\.gguf_file" if item is table and table is not None else r"\.gguf"
        require(isinstance(item, Mapping) and not set(item) - {"name", "size", "sha256"}
                and match(item.get("name"), r"[A-Za-z0-9][A-Za-z0-9_.-]*" + suffix)
                and number(item.get("size"), 1), "Expected a GGUF basename and positive byte size.")
        if verify or "sha256" in item:
            require(match(item.get("sha256"), "[0-9a-f]{64}"), "Expected a lowercase SHA-256.")
    require(len({f["name"] for f in files}) == len(files), "Duplicate model file.")
    split = re.fullmatch(r"(.+)-([0-9]{5})-of-([0-9]{5})\.gguf", model["name"])
    if split or shards:
        require(split and split[2] == "00001" and int(split[3]) == len(shards) + 1 + int(table is not None)
                and all(f["name"] == f"{split[1]}-{i:05d}-of-{split[3]}.gguf"
                        for i, f in enumerate(shards, 2)), "Declare every numbered GGUF part in order.")
    return files


def chonkcpp_plan(instances, models, defaults, mount, download, verify):
    require(isinstance(models, Mapping), "models must be a mapping.")
    legacy = instances is None
    if legacy:
        require(not models, "Set instances to select entries in models.")
        instances = [dict(name="default", model_ref="default", served_model_name=defaults["served_model_name"])]
        models = {"default": defaults["source"]}
    require(isinstance(instances, list) and instances, "Use a non-empty instances list or null for the singleton.")
    for ref, model in models.items():
        require(match(ref, r"[A-Za-z0-9][A-Za-z0-9_.-]*") and isinstance(model, Mapping)
                and not set(model) - MODEL_KEYS, "Invalid model reference or model fields.")

    defaults = dict({"shared_experts": "off", "vram_budget_mib": 0}, **defaults)
    workers, sources, aliases, names, paths = [], {}, {}, set(), set()
    per_gpu, sharing = {}, {}
    for spec in instances:
        require(isinstance(spec, Mapping) and not set(spec) - OPTIONS - {
            "name", "enabled", "model_ref", "model_family", "served_model_name"}, "Invalid instance fields.")
        name = spec.get("name")
        require(match(name, r"[A-Za-z0-9][A-Za-z0-9_.-]{0,62}") and not name.endswith("-watchdog")
                and name not in names, "Use distinct instance names without the reserved -watchdog suffix.")
        names.add(name)
        require(isinstance(spec.get("enabled", True), bool), f"{name}: enabled must be boolean.")
        if not spec.get("enabled", True):
            continue
        ref = spec.get("model_ref")
        require(isinstance(ref, str) and ref in models, f"{name}: unknown model_ref.")
        model = models[ref]
        family = spec.get("model_family", model.get("model_family", defaults["model_family"]))
        require(family in FAMILIES and family == model.get("model_family", family),
                f"{name}: expected a matching launcher family from {FAMILIES}.")
        alias = spec.get("served_model_name", ref)
        require(match(alias, r"[A-Za-z0-9][A-Za-z0-9_.-]*"), f"{name}: invalid served_model_name.")
        opts = {key: spec.get(key, defaults[key]) for key in OPTIONS}
        try:
            require(isinstance(opts["bind_host"], str), f"{name}: expected an IPv4 bind_host.")
            host = str(IPv4Address(opts["bind_host"]))
        except ValueError as exc:
            raise AnsibleFilterError(f"{name}: invalid IPv4 bind_host.") from exc
        require(number(opts["gpu_index"], 0) and number(opts["port"], 1024, 65535)
                and opts["vram_tier"] in ("8GB", "10GB", "12GB", "16GB", "24GB", "32GB", "48GB", "96GB")
                and number(opts["parallel"], 1, 32) and number(opts["context"], 512 * opts["parallel"], 1048576)
                and number(opts["ubatch"], 1, opts["context"]) and number(opts["cache_mib"], 0),
                f"{name}: invalid GPU, port, VRAM tier, context, slots or cache settings.")
        require(all(w["port"] != opts["port"] for w in workers), f"{name}: duplicate port.")
        mode, budget = opts["shared_experts"], opts["vram_budget_mib"]
        require(mode in ("off", "auto", "pinned", "pageable", "memfd") and number(budget, 0, 2147483647),
                f"{name}: invalid shared_experts or vram_budget_mib.")
        if mode != "off" or budget:
            require(defaults.get("fork") is True, f"{name}: shared experts and VRAM budgets require the fork archive.")
        if mode != "off":
            require(verify, f"{name}: shared experts require model hash verification.")
            group = (ref, mode == "memfd")
            sharing[group] = sharing.get(group, 0) + 1
        require(not (budget and opts["cache_mib"]), f"{name}: a VRAM budget requires cache_mib=0.")
        per_gpu.setdefault(opts["gpu_index"], []).append(opts)
        signature = (ref, family, opts["context"] // opts["parallel"])
        require(aliases.setdefault(alias, signature) == signature,
                f"{name}: replicas must share model_ref, model_family and context per slot.")
        if ref not in sources:
            folder = model.get("model_dir", defaults["source"]["model_dir"])
            require(match(folder, r"(/[a-zA-Z0-9_.+-]+)+") and (folder == mount or folder.startswith(mount + "/"))
                    and not {".", ".."}.intersection(folder.split("/")), f"{ref}: unsafe model_dir.")
            mirror = model.get("mirror_url", defaults["source"]["mirror_url"])
            require(isinstance(mirror, str) and ((not download and not mirror) or
                    match(mirror, r"https?://[^@/?#\s]+(/[^?#\s]*)?")), f"{ref}: check mirror_url and download_models.")
            files = files_for(model, verify, family)
            for item in files:
                path = folder + "/" + item["name"]
                require(path not in paths, "Overlapping files across models. Use one shared model_ref for replicas.")
                paths.add(path)
            sources[ref] = dict(ref=ref, directory=folder, mirror=mirror, files=files,
                                family=family, model=model["model"], draft=model.get("draft"),
                                host_table=model.get("host_table"))
        source = sources[ref]
        require(source["family"] == family, f"{name}: model_family differs for the same model_ref.")
        workers.append(dict(opts, name=name, source=source, alias=alias,
                            shared_ordinal=sharing[group] if mode != "off" else 0,
                            service=defaults["service_name"] if legacy else f"chonkcpp@{name}.service",
                            manifest="model-storage.json" if legacy else f"model-storage-{name}.json",
                            host="127.0.0.1" if host == "0.0.0.0" else host))

    for gpu, peers in per_gpu.items():
        if len(peers) > 1:
            require(all(w["vram_budget_mib"] for w in peers),
                    f"duplicate gpu_index {gpu}: every worker on this device needs a positive vram_budget_mib.")
            require(len({w["vram_tier"] for w in peers}) == 1, f"GPU {gpu}: conflicting VRAM tiers.")
        total = sum(w["vram_budget_mib"] for w in peers)
        require(total <= int(peers[0]["vram_tier"][:-2]) * 1024, f"GPU {gpu}: budgets exceed declared VRAM tier.")
    for worker in workers:
        worker["device_budget_mib"] = sum(w["vram_budget_mib"] for w in per_gpu[worker["gpu_index"]])

    backends = [dict(name=w["name"], model=w["alias"], host=w["host"], port=w["port"]) for w in workers]
    return dict(workers=workers, sources=list(sources.values()), backends=backends)


class FilterModule:
    def filters(self):
        return {"chonkcpp_plan": chonkcpp_plan}
