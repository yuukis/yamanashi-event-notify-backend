# 本番環境の構築と移行

Ubuntu のサーバーに Docker と Nginx で構築する手順です。`notify.example.com` は実際のドメインに置き換えてください。コマンドは sudo を使える管理用ユーザーで実行します。

## 方針

- 本番のファイルは root 所有にし、開発用ユーザーから `.env` と DB を読めないようにする
- 開発用ユーザーを `docker` グループに入れない（実質的に root 権限と同じになるため）
- アプリは `127.0.0.1` だけで待ち受け、外部には Nginx から HTTPS で公開する
- `.env`（VAPID 秘密鍵）と DB のバックアップを同じ場所に置かない。両方そろうと、なりすまし通知を送れる

## 既存の環境を更新する場合

コンテナが一般ユーザー（UID 10001）で動くようになったため、**最初の 1 回だけ DB の所有者を変更します**。変更しないと、`Database is not writable` というエラーで起動しません。

更新前に「[バックアップ](#バックアップ)」の手順で DB を保存してから、リポジトリのディレクトリで実行します。`--project-name` などを付けて運用している場合は、同じオプションを付けてください。

```bash
git pull
sudo docker-compose build --pull
sudo docker-compose down
sudo chown -R 10001:10001 instance
sudo chmod 700 instance
sudo docker-compose up -d
sudo docker-compose logs --tail 50
```

Nginx が別のサーバーや別のコンテナで動いている場合、`127.0.0.1` には接続できません。`.env` の `BIND_ADDRESS` に、Nginx から接続できる**プライベートアドレス**を指定してください。

**グローバル IP アドレスや `0.0.0.0` は指定しないでください。** Docker が公開したポートは `ufw` の設定をすり抜けることがあり、HTTPS もレート制限もない API がインターネットに公開されるおそれがあります。やむを得ず使う場合は、VPS 事業者側のファイアウォールで、Nginx のサーバーからの接続だけを許可してください。

## 新しいサーバーに構築する

### 1. パッケージとファイアウォール

```bash
sudo apt update
sudo apt install docker.io docker-compose-v2 nginx certbot python3-certbot-nginx
sudo ufw allow OpenSSH
sudo ufw allow 'Nginx Full'
sudo ufw enable
sudo ufw status
```

SSH を標準以外のポートで使っている場合は、`ufw enable` の前にそのポートを許可してください。許可しないと接続できなくなります。

### 2. アプリの配置

```bash
sudo install -d -m 700 /opt/yamanashi-event-notify-backend
sudo git clone https://github.com/yuukis/yamanashi-event-notify-backend.git /opt/yamanashi-event-notify-backend
sudo -i
cd /opt/yamanashi-event-notify-backend
install -m 600 .env.sample .env
install -d -m 700 -o 10001 -g 10001 instance
nano .env
docker compose build --pull
```

以降の `docker compose` と `instance/` の操作は、この root のシェルで、このディレクトリから実行します。

**移行の場合は、`.env` に旧サーバーと同じ VAPID 鍵を設定します。** 新しい鍵にすると、すべての利用者の再登録が必要になります。

### 3. Nginx

```bash
cp deploy/nginx.conf.example /etc/nginx/sites-available/notify
nano /etc/nginx/sites-available/notify
ln -s /etc/nginx/sites-available/notify /etc/nginx/sites-enabled/notify
nginx -t && systemctl reload nginx
```

## 旧サーバーから移行する

API の URL と VAPID 鍵が変わらなければ、利用者の再登録は不要です。切り替え中は、新しい登録と解除が一時的にできなくなります。

**新旧のサーバーを同時に動かさないでください。** 同じ通知が 2 回届きます。

1. 前日までに、DNS の TTL を短くする（300 秒など）
2. 新しいサーバーで、上の「新しいサーバーに構築する」を済ませる（アプリはまだ起動しない）
3. 旧サーバーでアプリを停止し、DB を取り出す

   ```bash
   sudo docker stop yamanashi-event-notify-backend
   sudo install -m 600 -o "$USER" instance/subscriptions.db ~/subscriptions.db
   ```

4. 手元の PC を経由して、新しいサーバーの管理用ユーザーに DB を送る

   ```bash
   scp -3 old-server:subscriptions.db new-server:subscriptions.db
   ```

5. 新しいサーバーの root のシェルで、DB を配置して起動する（`<管理用ユーザー>` は置き換える）

   ```bash
   install -m 600 -o 10001 -g 10001 /home/<管理用ユーザー>/subscriptions.db instance/subscriptions.db
   docker compose up -d
   docker compose logs --tail 50
   curl http://127.0.0.1:5000/
   ```

   ログに `Scheduler started` が出て、`{"status":"ok"}` が返れば成功です。

6. DNS を新しいサーバーに向ける。IPv6 の AAAA レコードがある場合は、それも変更または削除する
7. DNS の反映後、証明書を取得する

   ```bash
   certbot --nginx -d notify.example.com --redirect
   certbot renew --dry-run
   curl https://notify.example.com/
   ```

8. 実際のブラウザで、登録と通知の受信を確認する

### 切り戻し

新しいサーバーで `docker compose down` を実行し、DNS を戻してから、旧サーバーで `sudo docker start yamanashi-event-notify-backend` を実行します。移行後の登録も残したい場合は、旧サーバーを起動する前に、新しいサーバーの DB を書き戻します。

### 移行後の片付け

新しいサーバーで問題がないことを確認してから行います。

- 新旧のサーバーと手元に残った、転送用の `subscriptions.db` を削除する
- 旧サーバーの `.env`、DB、バックアップ、Docker イメージを削除する。以前のイメージには `.env` や DB が含まれている可能性がある
- DNS の TTL を元に戻す

## 自動バックアップ

毎日 4 時 15 分に DB をバックアップし、14 日より古いものを削除します。保存先は、root だけが読める `/var/lib/yamanashi-event-notify-backup/` です。

### 設定

root のシェルで、`/opt/yamanashi-event-notify-backend` から実行します。

```bash
cp deploy/yamanashi-event-notify-backup.service deploy/yamanashi-event-notify-backup.timer /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now yamanashi-event-notify-backup.timer
```

すぐに 1 回実行して、結果を確認します。

```bash
systemctl start yamanashi-event-notify-backup.service
journalctl -u yamanashi-event-notify-backup.service -n 20 --no-pager
ls -l /var/lib/yamanashi-event-notify-backup/
systemctl list-timers yamanashi-event-notify-backup.timer
```

`Subscriptions: 件数` と `Created ...` が表示されれば成功です。`git pull` で `.service` や `.timer` が変わったときは、`cp` と `daemon-reload` をもう一度実行してください。

### 注意

- **失敗しても通知は届きません。** 月に 1 回の再ビルドのときに、`systemctl --failed` に表示されないことと、最新のバックアップの日付を確認してください
- **購読が急に減ると、失敗として記録します。** ファイル名の末尾（`-n123`）が購読の件数です。残っているバックアップの最大件数の半分未満になると、`SUBSCRIPTIONS_DROPPED` というファイルに記録し、古いバックアップの削除を止めます。その後に件数が増えても、このファイルがある間は毎日失敗になります。DB が失われていないか確認し、必要なら復元してから、次のコマンドで再開してください。14 日より古いバックアップは、次の実行で削除されます

  ```bash
  rm /var/lib/yamanashi-event-notify-backup/SUBSCRIPTIONS_DROPPED
  ```
- **対象は `instance/subscriptions.db` だけです。** `.env` の `DATABASE_URI` で別の DB を指定していると、バックアップも復元もエラーで止まります
- **バックアップは同じサーバーにあります。** サーバーごと失われる場合に備え、ときどき別の場所にもコピーしてください。そのとき、`.env` と同じ場所には置かないでください

### 復元

root のシェルで、`/opt/yamanashi-event-notify-backend` から実行します。

```bash
ls -l /var/lib/yamanashi-event-notify-backup/
deploy/restore.sh /var/lib/yamanashi-event-notify-backup/<ファイル名>
```

バックアップを検査してからアプリを止め、DB を入れ替えて起動します。起動に失敗した場合は、元の DB に戻します。

- バックアップより後の登録と解除は失われます
- 同じ通知が再送されないよう、確認済みイベントの記録は消去します。復元の前後に追加されたイベントは通知されないことがあります
- 元の DB は `instance/subscriptions.db.before-restore-<日時>` に残ります。動作を確認したら削除してください（同じ名前の `-journal` があれば、それも削除します）
- 別の Compose プロジェクト名で起動している場合は中止します。`COMPOSE_PROJECT_NAME=<プロジェクト名> deploy/restore.sh ...` のように、起動時と同じ名前を指定してください
- `The app could not be stopped` と表示されたら、アプリを止められなかったため、元の DB に戻していません。Docker の状態を確認し、次のコマンドで戻してください。`docker compose stop` が成功するまで、ファイルを動かさないでください

  ```bash
  docker compose stop
  rm -f instance/subscriptions.db instance/subscriptions.db-journal
  mv instance/subscriptions.db.before-restore-<日時> instance/subscriptions.db
  # 同じ日時の -journal があるときだけ実行します
  mv instance/subscriptions.db.before-restore-<日時>-journal instance/subscriptions.db-journal
  docker compose up -d
  ```
- `has an unfinished transaction` と表示されたら、そのファイルには書き込み途中の変更が残っています。次のコマンドで変更を取り消し、`-journal` が消えたことを確認してから、もう一度実行してください

  ```bash
  python3 -c "import sqlite3, sys; print(sqlite3.connect(sys.argv[1]).execute('PRAGMA integrity_check').fetchone()[0])" <ファイル名>
  ```

## バックアップ

更新や移行の前に、手動でバックアップする手順です。稼働中でも安全にコピーできます。

```bash
sudo docker exec yamanashi-event-notify-backend python -c "
import os, sqlite3, time
os.umask(0o077)
dst = time.strftime('/app/instance/backup-%Y%m%d-%H%M%S.db')
s = sqlite3.connect('file:/app/instance/subscriptions.db?mode=ro', uri=True)
d = sqlite3.connect(dst)
s.backup(d)
print(dst, d.execute('select count(*) from subscription').fetchone()[0])"
```

`instance/` に、所有者だけが読める権限で作成されます。別の場所にもコピーし、コピー先でも `chmod 600` でほかのユーザーから読めないようにしてください。DB には購読者の宛先と鍵が入っています。

## 更新

```bash
sudo -i
cd /opt/yamanashi-event-notify-backend
git pull
docker compose build --pull
docker compose up -d
```

コードに変更がなくても、ベースイメージの更新を取り込むため、月に 1 回ほど実行してください。
