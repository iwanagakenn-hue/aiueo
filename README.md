# decode-bot

Discordの解読ボット（Base64/Hex/URL/ROT/Morse/HTMLエンティティ/Unicodeエスケープ/バイナリ/A1Z26 など）と、Roblox/Luaの静的解読（string.char / エスケープ / m[Y[...]] 数式畳み込み等）に対応。

## セットアップ

`powershell
pip install -r requirements.txt
`

Discord Developer Portal で Bot を作成し、**MESSAGE CONTENT INTENT** を ON にする。

## トークン設定（どちらか）

1. 環境変数
`powershell
$env:DISCORD_TOKEN="YOUR_TOKEN"
python -u bot.py
`

2. 	oken.txt（推奨: ローカルのみ）
- 	oken.txt の1行目にBotトークンを貼る
- 	oken.txt は .gitignore 済み（GitHubに上げない）

## 起動

`powershell
python -u bot.py
`

Windowsで落ちても自動再起動:
`powershell
.\run_bot.bat
`

## コマンド

- /decode /encode /dump /ping
- !decode ... !encode <mode> <text> !ping
- .dump <文字列> またはファイル添付で .dump → 解読結果を .txt で返す

## GitHubに上げる前の確認

- 	oken.txt に本物のトークンが入っていないこと（入っていても .gitignore で除外される）
- トークンはコードに書かない
