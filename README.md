# 霧ヶ峰

三菱電機のエアコンをLANから確認・操作するWebアプリです。電源・モード・風量などはECHONET Liteで操作します。設定温度は `/smart` で読み書きし、暖房・冷房・自動では16〜31℃を0.5℃刻みで指定できます。室温・外気温も `/smart` の値を優先して表示します。対応機器の除湿モードでは設定湿度を40〜70%の10%刻みで変更できます。

停止後の内部乾燥を `/smart` で検出すると、機器カードに「乾燥中」と表示します。設置済みの霧ヶ峰で取得した応答に基づく判定です。表示名は端末間で共有し、空欄で保存すると既定の名前に戻ります。

## 起動

Python 3.11以降と `cryptography` が必要です。Debian系でシステムのPythonを使う場合は `python3-cryptography` をインストールします。

エアコンと同じLANで実行します。リポジトリ直下に `.kirigamine.json` を作り、各機器のIPアドレスとECHONET Liteの識別番号（EPC `0x83` の16進表記）を設定します。

```json
{
  "devices": {
    "192.0.2.31": "fe0000060105020000fffe000001013001"
  }
}
```

例のアドレスと識別番号を実機の値に置き換えてください。DHCPでIPアドレスが変わったときは、同じ識別番号に対するIPアドレスを更新します。

```sh
python3 -B server.py
```

ブラウザで [http://127.0.0.1:8789](http://127.0.0.1:8789) を開きます。表示名はリポジトリ直下の `.names.json` に保存されます。

## Tailscale経由で使う

`deploy/` に、WebアプリとTailscale Serveを起動するsystemdユーザーサービスがあります。Webサービスは `~/kirigamine` と `/usr/bin/python3` を使います。配置先が異なる場合はサービス定義を調整してください。Tailscale側のサービス名は `deploy/kirigamine-serve.service` で指定します。`.kirigamine.json` には `"tailscale_host": "kirigamine.example.ts.net"` のように、実際のホスト名をトップレベルに追加します。アクセス制御はTailscale側で行います。

## CLIとテスト

```sh
python3 -B kirigamine.py status
python3 -B -m unittest -v
```

設定を変更する例は `python3 -B kirigamine.py set <IP> --temp 18.5` です。`<IP>` を操作したい機器のIPアドレスに置き換えてください。対応機器の除湿モードでは `--humidity 50` で湿度を設定できます。テストは実機を操作せずに実行できます。
