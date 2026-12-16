$ErrorActionPreference="Stop"
Set-Location $PSScriptRoot
$fx="$env:windir\Microsoft.NET\Framework64\v4.0.30319"
& "$fx\csc.exe" /nologo /codepage:65001 /target:winexe /out:AgentDock.exe "/lib:$fx\WPF" /r:WindowsBase.dll /r:PresentationCore.dll /r:PresentationFramework.dll /r:System.Xaml.dll /r:System.Web.Extensions.dll AgentCard.cs AgentDock.cs
if($LASTEXITCODE){exit 1}
$p=Start-Process .\AgentDock.exe -ArgumentList "--check" -WindowStyle Hidden -PassThru -Wait
"UI check exit $($p.ExitCode)"
exit $p.ExitCode
