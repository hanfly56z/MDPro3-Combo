param(
    [Parameter(Mandatory)][string]$BepInExGame,
    [Parameter(Mandatory)][string]$Output
)
$ErrorActionPreference = 'Stop'
$vswhere = Join-Path ([Environment]::GetFolderPath('ProgramFilesX86')) 'Microsoft Visual Studio\Installer\vswhere.exe'
$csc = & $vswhere -latest -find 'MSBuild\Current\Bin\Roslyn\csc.exe' | Select-Object -First 1
if (-not $csc) { throw '找不到 Visual Studio 的 Roslyn 编译器。' }
$base = (Resolve-Path -LiteralPath $BepInExGame).Path
$referenceNames = @(
    'dotnet\System.Private.CoreLib.dll', 'dotnet\System.Runtime.dll', 'dotnet\netstandard.dll', 'dotnet\System.Collections.dll',
    'dotnet\System.Collections.Concurrent.dll', 'dotnet\System.Linq.dll', 'dotnet\System.Console.dll',
    'dotnet\System.Diagnostics.Process.dll', 'dotnet\System.ComponentModel.Primitives.dll', 'dotnet\Microsoft.Win32.Primitives.dll',
    'dotnet\System.Threading.dll', 'dotnet\System.Runtime.InteropServices.dll',
    'BepInEx\core\BepInEx.Core.dll', 'BepInEx\core\BepInEx.Unity.IL2CPP.dll',
    'BepInEx\core\0Harmony.dll', 'BepInEx\core\Il2CppInterop.Runtime.dll',
    'BepInEx\interop\Il2Cppmscorlib.dll', 'BepInEx\interop\Assembly-CSharp.dll',
    'BepInEx\interop\UnityEngine.CoreModule.dll', 'BepInEx\interop\UnityEngine.IMGUIModule.dll',
    'BepInEx\interop\UnityEngine.InputLegacyModule.dll', 'BepInEx\interop\UnityEngine.TextRenderingModule.dll',
    'BepInEx\interop\UnityEngine.UI.dll', 'BepInEx\interop\UniTask.dll'
)
$options = foreach ($name in $referenceNames) {
    $file = Join-Path $base $name
    if (-not (Test-Path -LiteralPath $file)) { throw "缺少编译引用 $file" }
    "/reference:$file"
}
& $csc /nologo /noconfig /nostdlib /target:library /optimize+ /langversion:latest "/out:$Output" @options (Join-Path $PSScriptRoot 'ComboPlugin.cs')
if ($LASTEXITCODE) { throw "插件编译失败，退出代码 $LASTEXITCODE" }
