# MacSteamLauncher

## 概要

Apple Silicon Macで、SikarugirのGUIラッパーを介さずにWindows版Steamとゲームを起動するツールです。軽量な`arm64`ネイティブの`.app`スーパーバイザがSteamとゲームを直接起動し、プロファイルごとに描画バックエンドを選びます。

## 主な特徴

- ゲームごとにD3DMetal、DXMT、DXVK3を切り替えます。D3DMetalを選んだ場合、Steam WebHelperにはDXMTを自動で適用します。
- `cp -c`によるAPFSクローンでprefixを分離します。`scripts/migrate-engine`を使うと、エンジンを切り出してMacSteamLauncher単独の構成に移行でき、古いSikarugirアプリを退避できます。
- `RetinaMode`とWineのDPIを連動して切り替えます。Retinaをオフにすると`LogPixels`を96、オンにすると192に設定します。
- `--max-fps`で上限を設定できます。DXMTはプロファイルで指定した実行ファイルに限定して適用し、D3DMetalは`D3DM_MAX_FPS`、DXVK3は`DXVK_CONFIG`を使います。
- `--hud`でMetal HUDを表示し、ゲーム中に`Shift + F9`で表示を切り替えられます。macOS Game Modeに対応し、排他ロックと`wineserver -w`によって同じprefixを使う起動の競合を防ぎます。

## 動作要件

- Apple Silicon Mac
- macOS 14.6以降
- Rosetta 2
- Xcode Command Line Tools（`clang`、`codesign`、`git`を含む）
- Python 3
- 初回移行元となる、Steamを導入済みのSikarugir環境（未導入の場合は下の「事前準備」から進めます）

## 事前準備（まっさらなMacから始める場合）

すでに`~/Applications/Sikarugir/Steam.app`でWindows版Steamが動いている場合は、この節を飛ばして「導入」へ進んでください。

1. Rosetta 2とXcode Command Line Toolsを入れます。

   ```sh
   softwareupdate --install-rosetta
   xcode-select --install
   ```

2. Sikarugir Creatorを導入します（HomebrewまたはSikarugirの公式リリースから取得します）。

3. Sikarugir Creatorを開き、Wine 11系エンジン（`WS12WineSikarugir11.0_*`など、D3DMetal・DXMT・DXVK3を含む版）をインストールします。

4. Sikarugir Creatorで`Steam`という名前の空ラッパーを作成し、`~/Applications/Sikarugir/Steam.app`を生成します。

5. 生成した`Steam.app`のConfigure画面からWindows版Steamインストーラー（`SteamSetup.exe`）を実行してSteamを導入し、起動対象を`/Program Files (x86)/Steam/Steam.exe`に設定します。

6. SteamとSikarugirを完全に終了します。これで移行元の準備が完了です。

## 導入

1. リポジトリを取得します。

   ```sh
   git clone https://github.com/Twil3akine/mac-steam-launcher.git
   cd mac-steam-launcher
   ```

2. 環境を診断します。

   ```sh
   ./scripts/doctor
   ```

3. SikarugirのprefixをAPFSクローンします。Steamと`wineserver`を終了してから実行してください。

   ```sh
   ./scripts/prepare-prefix
   ```

4. エンジンを切り出し、MacSteamLauncher単独の構成に移行します。古いSikarugirアプリは退避されます。

   ```sh
   ./scripts/migrate-engine --archive-sikarugir
   ```

5. RetinaモードとWine DPIを標準設定にします。

   ```sh
   ./scripts/retina off
   ```

6. `.app`をビルドして`~/Applications`に配置します。

   ```sh
   ./scripts/build-app --install
   ```

7. RaycastやFinderから`~/Applications/MacSteamLauncher.app`を開くか、CLIからプロファイルを指定して起動します。

   ```sh
   open -a "$HOME/Applications/MacSteamLauncher.app" --args steam
   ```

`prepare-prefix`のクローン先は`~/Library/Application Support/MacSteamLauncher/prefix`です。APFSクローンにはAPFSボリュームが必要です。

## 使い方

### プロファイルとオプション

同梱プロファイルにはSteam用の`steam`、Street Fighter 6用の`sf6`、Party Animals用の`party-animals`、OUTLIER用の`outlier`があります。起動時にプロファイルとオプションを指定できます。

```sh
open -a "$HOME/Applications/MacSteamLauncher.app" --args sf6 --backend d3dmetal --max-fps 60 --hud
```

- `--backend`は`d3dmetal`、`dxmt`、`dxvk3`から選びます。
- `--max-fps`はゲームのFPS上限を指定します。
- `--no-dxr`はD3DMetalでDXRレイトレーシングの公開を無効にします。M3以降のMacでは既定で有効です。
- `--metalfx`はD3DMetalでMetalFXを有効にします。
- `--hud`はMetal HUDを有効にします。
- `--dry-run`は起動内容を表示し、ゲームを起動しません。
- `--print-env`は起動環境変数を表示します。

同梱プロファイルの既定値は[profiles.json](profiles.json)で確認できます。自分のプロファイルは`~/.config/mac-steam-launcher/profiles.json`に作成します。次の例では、`my-game`という名前でSteamアプリの起動引数と描画バックエンドを指定します。

```json
{
  "profiles": {
    "my-game": {
      "backend": "d3dmetal",
      "steam_args": ["-silent", "-applaunch", "<Steam App ID>"],
      "default_max_fps": 60,
      "no_dxr": true,
      "metalfx": true,
      "rosetta_avx": true,
      "description": "My game"
    }
  }
}
```

独自のJSONを使う場合は、起動時に`--profiles`でファイルを指定します。プロファイルで`dxmt_exe`を指定すると、`--max-fps`のDXMT設定をその実行ファイルに限定できます。`default_max_fps`はCLIで`--max-fps`を指定しない場合に使い、`no_dxr`と`metalfx`はD3DMetal使用時に限り対応する環境変数を設定します。`rosetta_avx`はRosettaでAVXを公開します。

### ゲーム設定の調整

`scripts/tune-games`は対応ゲームの設定を確認し、変更前の内容を保存してから調整します。`status`で状態を確認し、`apply`で変更、`restore`で保存した設定に戻せます。

```sh
./scripts/tune-games status
./scripts/tune-games apply --only sf6
./scripts/tune-games apply --only steam
./scripts/tune-games restore
```

`apply --only steam`はRemote Playをオフにし、インストール済みゲームのSteamオーバーレイをまとめてオフにします。

変更内容を先に確認するには`apply --dry-run`を使います。

## トラブルシューティング

### 画面表示が大きすぎる

Retina表示をオフにすると、`RetinaMode`とWine DPIが標準設定になります。

```sh
./scripts/retina off
```

### ゲーム中にHUDを切り替える

起動時に`--hud`を付けるとMetal HUDが有効になります。ゲーム中に`Shift + F9`を押すと表示を切り替えられます。ファンクションキーがメディアキーとして動作する場合は`Shift + Fn + F9`を押してください。

### Unreal Engine製ゲームでVC++ 2015–2022の再インストールを求められる

Steam経由の起動で再要求が続く場合は、Steamのゲームプロパティにある起動オプションで`Binaries/Win64`内のShipping実行ファイルを直接指定して起動する方法があります。次は書式の例です。ゲーム名とパスは環境に合わせて変更してください。

```text
"C:\Program Files (x86)\Steam\steamapps\common\<Game>\Binaries\Win64\<Game>-Win64-Shipping.exe" %command%
```

### Steamがアップデートを繰り返し要求する

古いSikarugir側とMacSteamLauncher側を同時に起動すると、同じSteam環境が競合することがあります。両方のSteamと`wineserver`を終了し、Sikarugir側からもSteamが起動していないことを確認してください。

### Game Modeを確認する

ゲームをmacOSのネイティブフルスクリーンで表示し、`Command + Esc`でGame Overlayを開きます。Game Modeが有効か確認してください。

## 免責・ライセンス

このリポジトリにWine、D3DMetal、DXMT、DXVK、MoltenVK、Steamのバイナリは含まれません。各ソフトウェアは別途入手してください。本ツールのライセンスは[MIT License](LICENSE)です。
