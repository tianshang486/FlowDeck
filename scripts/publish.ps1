<#
.SYNOPSIS
    FlowDeck 一键发布脚本：改版本号 -> 构建 -> 校验 -> 上传 PyPI。

.EXAMPLE
    # 按当前版本号（_version.py 里的值）发布到正式 PyPI
    .\scripts\publish.ps1 -Token pypi-AgEIcHlxxxx

    # 升级版本号到 0.2.2 并发布
    .\scripts\publish.ps1 -Version 0.2.2 -Token pypi-AgEIcHlxxxx

    # 先发 TestPyPI 演练（需要 test.pypi.org 的 token）
    .\scripts\publish.ps1 -Test -Version 0.2.2 -Token pypi-AgEIcHlxxxx

    # 不带 -Token 时会交互式提示输入（输入不回显、不留命令历史）
#>
param(
    # 目标版本号；不传则沿用 src/flowdeck/_version.py 里的当前值
    [string]$Version,

    # PyPI API Token（pypi- 开头）。不传则交互式输入，也可预先放进环境变量 PYPI_TOKEN
    [string]$Token,

    # 上传到 TestPyPI（https://test.pypi.org）演练
    [switch]$Test,

    # 跳过发布前确认
    [switch]$Yes
)

# 注意：不能用 $ErrorActionPreference = "Stop"——PS5 会把原生命令（uv/uvx）写到
# stderr 的进度信息当作错误记录，直接中断脚本。改为依赖 $LASTEXITCODE 判断成败。
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

# ---------- 1. 版本号：改 _version.py（pyproject 动态读取，单一来源） ----------
$versionFile = Join-Path $root "src\flowdeck\_version.py"
$current = (Get-Content $versionFile -Raw) -replace '(?s).*__version__\s*=\s*"([^"]+)".*', '$1'
if (-not $current) { throw "无法从 _version.py 读取版本号" }

if ($Version) {
    $content = [IO.File]::ReadAllText($versionFile) -replace '__version__ = "[^"]+"', "__version__ = `"$Version`""
    # 必须写 UTF-8 无 BOM：PS5 的 Set-Content -Encoding UTF8 自带 BOM，
    # 会让 hatchling 解析 ^__version__ 正则失败、构建直接报错
    [IO.File]::WriteAllText($versionFile, $content, (New-Object Text.UTF8Encoding $false))
    $current = $Version
    Write-Host "[1/5] 版本号已更新为 $current" -ForegroundColor Green
} else {
    Write-Host "[1/5] 使用当前版本号 $current（如需升级请加 -Version 参数）" -ForegroundColor Cyan
}

# ---------- 2. 确认 ----------
$target = if ($Test) { "TestPyPI (test.pypi.org)" } else { "PyPI (pypi.org)" }
if (-not $Yes) {
    Write-Host ""
    Write-Host "即将发布 flowdeck $current 到 $target" -ForegroundColor Yellow
    $answer = Read-Host "确认发布？(y/N)"
    if ($answer -ne "y") { Write-Host "已取消"; exit 0 }
}

# ---------- 3. 清理旧产物并构建 ----------
Write-Host "[2/5] 清理 dist 并构建..." -ForegroundColor Cyan
Remove-Item (Join-Path $root "dist\flowdeck-*") -Force -ErrorAction SilentlyContinue
uv build
if ($LASTEXITCODE -ne 0) { throw "uv build 失败" }

# ---------- 4. 元数据校验 ----------
Write-Host "[3/5] twine check 元数据校验..." -ForegroundColor Cyan
uvx twine check dist\flowdeck-$current*
if ($LASTEXITCODE -ne 0) { throw "twine check 未通过" }

# ---------- 5. 上传 ----------
# Token 优先级：参数 > 本地文件 scripts\pypi_token.local（不入 git）> 环境变量 PYPI_TOKEN > 交互输入
$username = "__token__"
if (-not $Token) {
    $tokenFile = Join-Path $PSScriptRoot "pypi_token.local"
    if (Test-Path $tokenFile) {
        $Token = (Get-Content $tokenFile -Raw).Trim()
        if ($Token) { Write-Host "已从本地文件读取 token：scripts\pypi_token.local" -ForegroundColor DarkGray }
    }
}
if (-not $Token) { $Token = $env:PYPI_TOKEN }
if (-not $Token) {
    $secure = Read-Host "请输入 PyPI API Token（输入不回显）" -AsSecureString
    $Token = [Runtime.InteropServices.Marshal]::PtrToStringBSTR(
        [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure))
}

Write-Host "[4/5] 上传到 $target ..." -ForegroundColor Cyan
$env:TWINE_USERNAME = $username
$env:TWINE_PASSWORD = $Token
try {
    if ($Test) {
        uvx twine upload --non-interactive --repository testpypi dist\flowdeck-$current*
    } else {
        uvx twine upload --non-interactive dist\flowdeck-$current*
    }
    if ($LASTEXITCODE -ne 0) { throw "上传失败" }
} finally {
    # 用完立即从环境变量清除，避免残留
    Remove-Item Env:TWINE_USERNAME -ErrorAction SilentlyContinue
    Remove-Item Env:TWINE_PASSWORD -ErrorAction SilentlyContinue
}

Write-Host "[5/5] 完成！" -ForegroundColor Green
if ($Test) {
    Write-Host "查看：https://test.pypi.org/project/flowdeck/$current/"
    Write-Host "测试安装：pip install -i https://test.pypi.org/simple/ flowdeck==$current"
} else {
    Write-Host "查看：https://pypi.org/project/flowdeck/$current/"
    Write-Host "安装：pip install flowdeck"
}
