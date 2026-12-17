param([switch]$Preview)
# 源码目录同时也是运行目录时，overlay\core 与运行环境里各有一份同名代码。
# 启动前把两边对齐：内容不同的文件，以修改时间较新的一份为准。
# 只处理 overlay\core 下的 Python 文件；config_*.py 属于个人设置，不在这里处理。
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$source = Join-Path $root 'overlay\core'
$runtime = Join-Path $root 'CapsWriter\CapsWriter-Offline\core'
if (-not (Test-Path -LiteralPath $source) -or -not (Test-Path -LiteralPath $runtime)) { return }
$log = Join-Path $root '部署记录\overlay-sync.log'
# 只用 .NET 和基础命令：从 PowerShell 7 环境间接调用 Windows PowerShell 时，Utility 模块里的命令可能加载不了。
function Get-Digest([string]$path) {
    $sha = [Security.Cryptography.SHA256]::Create()
    try { [BitConverter]::ToString($sha.ComputeHash([IO.File]::ReadAllBytes($path))) } finally { $sha.Dispose() }
}
foreach ($file in Get-ChildItem -LiteralPath $source -Recurse -File -Filter '*.py') {
    $relative = $file.FullName.Substring($source.Length).TrimStart('\')
    $target = Join-Path $runtime $relative
    if (-not (Test-Path -LiteralPath $target)) {
        $from = $file.FullName; $to = $target; $direction = 'overlay -> runtime (new)'
    } elseif ((Get-Digest $file.FullName) -eq (Get-Digest $target)) {
        continue
    } elseif ((Get-Item -LiteralPath $target).LastWriteTimeUtc -gt $file.LastWriteTimeUtc) {
        $from = $target; $to = $file.FullName; $direction = 'runtime -> overlay'
    } else {
        $from = $file.FullName; $to = $target; $direction = 'overlay -> runtime'
    }
    if ($Preview) { $direction + '  ' + $relative; continue }
    New-Item -ItemType Directory -Path (Split-Path -Parent $to) -Force | Out-Null
    Copy-Item -LiteralPath $from -Destination $to -Force
    if (Test-Path -LiteralPath (Split-Path -Parent $log)) {
        ([DateTime]::Now.ToString('yyyy-MM-dd HH:mm:ss') + '  ' + $direction + '  ' + $relative) | Add-Content -LiteralPath $log -Encoding UTF8
    }
    $direction + '  ' + $relative
}
