"""Submit a CT-local video, wait for RelayVSR and stream the MP4 to this client."""

import argparse
import json
from pathlib import Path
import shutil
import time
from urllib.request import ProxyHandler, Request, build_opener
from uuid import uuid4

HTTP = build_opener(ProxyHandler({}))


def api(url, body=None):
    data = json.dumps(body).encode() if body is not None else None
    request = Request(url, data=data, headers={"Content-Type": "application/json"})
    with HTTP.open(request, timeout=30) as response:
        return json.load(response)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("video", help="Absolute input path on the CT")
    parser.add_argument("output", type=Path, help="New local filename")
    parser.add_argument("--url", default="http://127.0.0.1:8350/v1")
    parser.add_argument("--ratio", type=float, help="Defaults to the loaded model's native scale")
    parser.add_argument("--timeout", type=int, default=3600, help="Polling deadline in seconds")
    args = parser.parse_args()
    if not args.video.startswith("/") or args.output.exists() or not args.output.parent.is_dir() or args.timeout <= 0:
        parser.error("Provide an absolute input path, a new local output in an existing directory and a positive timeout.")
    base = args.url.rstrip("/")
    model = api(base + "/service/metadata")["model_cls"]
    scale = {"relayvsr_x2": 2, "relayvsr_x4": 4}.get(model)
    ratio = args.ratio if args.ratio is not None else scale
    if not scale or not 1 <= ratio <= scale:
        parser.error(f"Unsupported model or ratio for {model}. Valid maximum: {scale}")
    task = api(base + "/tasks/video/", {
        "video_path": args.video, "save_result_path": f"relayvsr-{uuid4().hex}.mp4",
        "sr_ratio": ratio, "seed": 42,
    })
    url = base + "/tasks/" + task["task_id"]
    print(f"Polling {url}/status", flush=True)
    deadline = time.monotonic() + args.timeout
    while time.monotonic() < deadline:
        status = api(url + "/status")
        if status["status"] == "completed":
            break
        if status["status"] not in ("pending", "processing"):
            raise SystemExit(status.get("error") or status["status"])
        time.sleep(2)
    else:
        raise SystemExit("Polling timed out. Check the task before resubmitting.")
    with HTTP.open(url + "/result", timeout=120) as response, args.output.open("xb") as output:
        shutil.copyfileobj(response, output)
    print(f"Saved {args.output}. Server copy: {status['save_result_path']}")


if __name__ == "__main__":
    main()
