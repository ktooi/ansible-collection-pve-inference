# chonk.cpp のモデルを NFS に置く

[NFS 用 Vars](nfs.yml) をコレクションの外にコピーし、公開先と保存ディレクトリを編集します。
`ct_runtime_chonkcpp_model_mount` は CT 内のマウント先です。
`ct_runtime_chonkcpp_model_dir` はこのパス自身、またはその下の GGUF があるディレクトリです。
モデルのファイル名・サイズ・SHA-256 は [Role の既定値](../../roles/ct_runtime_chonkcpp/defaults/main.yml) にあります。
既定の 512K 構成は MTP 無効で、本体の GGUF だけを使用します。

- 同期済みの共有は読み取り専用を推奨します。CT に公開できる範囲の export を指定してください。
- CT 内のマウント先には空の専用ディレクトリを使います。停止中の CT のルートディスクは検査しません。既存データの移動・削除は行いません。
- 非特権 CT は UID/GID の変換後も `chonkcpp` ユーザーがディレクトリを通過し、ファイルを開けるようにします。NAS の所有権や `root_squash` は変更しません。
- コントローラーで `ansible.posix` が必要です。コレクションを `--no-deps` で導入した場合は `ansible-galaxy collection install ansible.posix` で追加できます。
- 以下はコレクションのディレクトリから実行する例です。インベントリとホスト名を置き換えます。

## A. PVE でマウントし、CT に bind mount する

非特権 CT でも使えます。`ct_runtime_chonkcpp_nfs_mount_in_ct: false` のまま、
対象の `ct_instance_model_vmid` を整数で、`ct_instance_model_slot` を未使用の `mpN` で設定します。
PVE 上の `ct_instance_model_host_path` は `/mnt/` 配下の空の専用パスにします。
`pct config <VMID>` で既存のマウントを確認します。

```bash
cp examples/chonkcpp/nfs.yml ~/chonk-storage.yml
# ~/chonk-storage.yml を編集してから実行
ansible-playbook -i ~/inventory playbooks/chonkcpp_storage.yml \
  --limit pve-node -e @"$HOME/chonk-storage.yml" --check
```

新しい割り当ては計画停止中に同じコマンドから `--check` を外して適用します。
Playbook は CT の電源状態を変更しません。適用後に CT を起動し、下の共通手順に進みます。
既存の割り当てが一致する場合は稼働中にも再適用できます。

起動時に PVE の `pve-container@<VMID>.service` が export とアクセスモードを確認します。
NAS が利用できない場合はこの CT 全体の起動を止めます。復旧後は PVE 側のマウントを確認してから CT を起動してください。
bind mount の内容は CT のバックアップ対象外です。移行時は移行先ノードにも同じマウントと起動設定が必要です。

## B. CT 内で直接マウントする

信頼できる特権 CT で、既に NFS をマウントできる場合は、`ct_runtime_chonkcpp_nfs_mount_in_ct: true`
に変更して共通手順へ進みます。`chonkcpp_storage.yml` は実行しません。非特権 CT には A を推奨します。

PVE の生成プロファイルが拒否する場合は、対象 CT の **作成用 Vars** に次を追記します。
ランタイム用 Vars だけに書いても PVE 側には反映されません。

```yaml
ct_instance_allow_nfs_mount: true
ct_instance_restart_on_nfs_mount_change: false
```

1. `pct config <VMID>` で特権設定と `lxc.apparmor.profile` の有無を確認します。明示したプロファイルは PVE の自動生成より優先されます。手動で `unconfined` を追加済みなら、影響を確認し、計画停止中にその回避策を解除します。Role は既存のプロファイルを変更しません。
2. 作成時と同じインベントリ、PVE ノード、対象 CT の Vars で `playbooks/ct_create.yml` を再実行します。既存の features に `mount=nfs` を追加します。GPU 設定変更による再起動も避ける場合は `ct_instance_restart_on_nvidia_passthrough_change: false` を明示します。
3. `pct pending <VMID>` で他の反映待ちの変更を確認し、稼働中ならメンテナンス時に PVE から `pct reboot <VMID>` を実行します。停止中なら次の起動で反映されます。`pct config <VMID> --current 1` で mount の一覧に `nfs` があることを確認します。
4. CT 側の `ct_runtime_chonkcpp_nfs_mount_in_ct` を true にして共通手順へ進みます。

許可の単位は NFS ファイルシステム全体です。接続先と読み書き権限は NAS 側でも制限してください。
`access denied by server` が出た場合は [AppArmor の診断手順](../../roles/model_nfs/README.md#lxc-and-apparmor) で PVE の監査ログも確認します。

## 共通のデプロイと確認

```bash
ansible-playbook -i ~/inventory playbooks/runtime_chonkcpp.yml \
  --limit ct-chonk -e @"$HOME/chonk-storage.yml"
# CT 内
findmnt -M /mnt/models -o TARGET,SOURCE,FSTYPE,OPTIONS
systemctl status chonkcpp.service
curl -fsS http://127.0.0.1:8320/v1/models
```

既にマウント済みの NFS を利用する場合も A の PVE 用 Playbook を省略できます。
`nfs_mount_in_ct` は false とし、`nfs_src` と `nfs_read_only` は実際のマウントに合わせます。
他のファイルシステムを利用するときは、別ファイルシステムとして事前にマウントして `nfs_src` を空にします。

| `ct_runtime_chonkcpp_download_models` | `ct_runtime_chonkcpp_verify_model_hash` | 動作 |
|---|---|---|
| false | true | 同期済み GGUF を毎回 SHA-256 で検査。不一致なら停止 |
| false | false | 既存ファイルの種別・サイズと読み取り権限を検査 |
| true | true | 欠落・サイズ違い・ハッシュ不一致のファイルを取得して検証 |
| true | false | 欠落・サイズ違いのファイルを取得してバイト数を検査 |

SHA-256 を省くと同じサイズの破損や改変は検出できません。初回は有効にして確認してください。
起動時はマウントとファイルの種別・サイズ・読み取り権限を確認します。
これらのスイッチは GGUF 専用です。実行バイナリは別途取得し、常に SHA-256 を検証します。

書き込む場合は `ct_runtime_chonkcpp_nfs_read_only: false` とし、`ct_runtime_chonkcpp_mirror_url`
に取得元の HTTP(S) ディレクトリを設定します。同じ共有への書き込みは 1 台に限定します。
転送中は同じディレクトリ内の `.ファイル名.part` を使います。残っている場合は書き込み元を確認し、
転送中でないことを確認してから回収してください。NAS が切断されると hard マウントの I/O が待機することがあります。

## 方式の変更・解除

設定の削除だけではアンマウントしません。サービス停止後、A では CT を停止し、該当する bind のみを PVE で解除します。
その CT の `/etc/systemd/system/pve-container@<VMID>.service.d/model-nfs.conf` も削除します。
他の利用者がいないことを確認し、マウントした側でアンマウントと対応する fstab 行の整理を行い、
`systemctl daemon-reload` を実行してください。NAS 上のモデルはそのまま残ります。

## 同じ CT で複数 GPU を使う

[複数インスタンス用 Vars](instances.yml) をコピーし、`ct_runtime_chonkcpp_models` の
`model_dir` をマウント先に合わせます。各モデルで共有するファイルは 1 回だけ検査・取得します。
同じ重みを使うレプリカにもプロセスごとに RAM が必要です。設定例の 3 プロセスをすべて有効にすると、
Role の見積もりで約 148 GiB に加えて実行時の余裕が必要です。複数プロセスのデプロイ時は
`memory.max` が `max` でも、`/proc/meminfo` の `MemTotal` と見積もりを照合します。
ホストの総容量が表示される環境では PVE 側の CT のメモリ上限も確認してください。

| 目的 | `ct_runtime_chonkcpp_instances` の編集 |
|---|---|
| ルーター経由で Nano 1 台から始める | `nano-b` と `qwen-a` に `enabled: false` を指定 |
| GPU 2 枚で Nano のセッションを分散 | `qwen-a` に `enabled: false` を指定 |
| GPU 2 枚で Nano と Qwen4 を併用 | `nano-b` を無効化し、`qwen-a` の `gpu_index` を 1 に変更 |
| GPU 3 枚で両方を試す | 各 GPU の番号・VRAM・空き RAM を確認して設定例を使用 |

`playbooks/runtime_chonkcpp.yml` に編集後の Vars を渡します。既存の単体サービスは
切り替え時に停止するため、メンテナンス時間を確保してください。既存の GGUF は残ります。
一度適用したインスタンスをリストから外すと、そのサービスと付属の監視も削除されます。

例のルーターは CT 内の `http://127.0.0.1:8320/v1` で待ち受けます。
OpenAI リクエストの `model` に `nemochonk-nano` または `qwen4` を指定します。
OpenCode から `X-OpenCode-Session-Id` が届けば、同じセッションは原則として同じレプリカを使用します。
ヘッダーがなければ処理中のリクエストが最も少ないレプリカに振り分けます。
外部から使う場合は認証付き TLS プロキシや SSH トンネルを用意してください。
