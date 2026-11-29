# MDPro3 Combo 推导

MDPro3 的 Windows 本地人机练习插件。它复用游戏的原生决斗规则和 YGOPro2 Combo 的 WindBot，提供游戏内回退和操作历史。

## 安装和使用

准备受安装器支持的 MDPro3 Windows x64 IL2CPP 发行包、64 位 Python 3.11 或更高版本，以及同级 `YGOPro2/WindBot/WindBot.Combo.exe`。安装器通过游戏文件校验，确认客户端及原生规则引擎与绑定程序集匹配。

1. 关闭 MDPro3。运行 `MDPro3.ComboSetup-v1.0.6.exe`，选择包含 `MDPro3.exe` 的目录，点击「安装」。
2. 启动 MDPro3，在主菜单右上角点「Combo 推导」。选择 AI、先后攻及 `Deck` 目录中的 `.ydk` 卡组。
3. 对局中按 `Ctrl+Z` 或点击「回退」。把鼠标放到「操作历史」列表上，用滚轮浏览，点击一条记录可回到该操作前。
4. 要移除插件，关闭游戏并在安装器中点「一键恢复原版」。自定义 BepInEx 配置会备份到 `MDPro3.Combo.Backup`。

回退时，插件用原生场面快照直接重建牌桌、连锁和当前选择。最近两个准备好的回退点能复用规则引擎和 AI 状态。较早的操作可能需要先在后台重算，完成后牌桌直接显示目标局面。

## 本地构建

构建需要 PowerShell 7、Visual Studio 的 Roslyn C# 编译器、Python 3.11+ 和 Windows .NET Framework 4 的 C# 编译器。准备一份用于构建的受支持 MDPro3 Windows x64 测试副本，安装 BepInEx 6.0.0-be.793 的 Windows x64 IL2CPP 版并启动一次，生成 `BepInEx/interop`、`BepInEx/unity-libs` 和 `BepInEx/config/BepInEx.cfg`。等待 BepInEx 日志确认互操作程序集生成完成后关闭游戏。下载的加载器和对应的 BepInEx 许可证文件在构建时单独提供。 [BepInEx 构建](https://builds.bepinex.dev/projects/bepinex_be/793) · [BepInEx 许可证](https://github.com/BepInEx/BepInEx/blob/dbc82f05b8ea34833de5b6a723eb60dd8398e0b1/LICENSE)

以下示例从仓库根目录运行。把示例路径替换为本机的实际路径。

```powershell
$game = 'C:\BuildInputs\MDPro3'
$loader = 'C:\BuildInputs\BepInEx'
$license = 'C:\BuildInputs\BepInEx-LICENSE.txt'
$output = Join-Path (Get-Location).Path 'build'
New-Item -ItemType Directory -Path $output -Force | Out-Null
$plugin = Join-Path $output 'MDPro3.Combo.dll'
& .\LocalDuel\Plugin\build_plugin.ps1 -BepInExGame $game -Output $plugin
python .\LocalDuel\Plugin\build_setup.py --loader $loader --reference-game $game --plugin $plugin --license-file $license --output (Join-Path $output 'MDPro3.ComboSetup-v1.0.6.exe')
```

`LocalDuel/Plugin` 包含游戏内插件和安装器源码。`LocalDuel` 下的 Python 脚本负责本地决斗和回退。`MDPro3-LocalDuel.cmd` 是早期外部控制窗口入口，应与 `LocalDuel` 一起放在游戏目录下使用。

仓库内容为插件与安装器源码。游戏文件、卡图、卡库、个人卡组、BepInEx 运行库及本机生成的互操作程序集均通过本地构建输入提供。 [MDPro3 上游](https://code.moenext.com/sherry_chaos/MDPro3)
