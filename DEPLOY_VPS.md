# VPS (Linux) で24時間動かす

## 1. サーバーに入れてセットアップ
```bash
sudo apt update
sudo apt install -y python3 python3-pip git
sudo mkdir -p /opt
cd /opt
sudo git clone https://github.com/iwanagakenn-hue/aiueo.git
cd /opt/aiueo
sudo python3 -m pip install -r requirements.txt
```

## 2. トークンを置く（1行だけ）
```bash
echo "YOUR_DISCORD_BOT_TOKEN" | sudo tee /opt/aiueo/token.txt > /dev/null
sudo chmod 600 /opt/aiueo/token.txt
```

## 3. 動作確認
```bash
cd /opt/aiueo
python3 -u bot.py
```
`Logged in as ...` が出ればOK。Ctrl+Cで止める。

## 4. 常駐化（systemd）
`decodebot.service` の `User=YOUR_USER` を実際のユーザー名に変更してから:
```bash
sudo cp /opt/aiueo/decodebot.service /etc/systemd/system/decodebot.service
sudo systemctl daemon-reload
sudo systemctl enable --now decodebot
sudo systemctl status decodebot
```

## ログ/操作
```bash
sudo journalctl -u decodebot -f
sudo systemctl restart decodebot
sudo systemctl stop decodebot
```

## 更新
```bash
cd /opt/aiueo
sudo git pull
sudo systemctl restart decodebot
```
