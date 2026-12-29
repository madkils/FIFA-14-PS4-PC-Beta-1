@echo off
rem FIFA 14 PC launcher: built with the C# compiler that comes with Windows (.NET Framework 4).
rem   launcher\fifa14\build.cmd [output.exe]
setlocal
set CSC=%WINDIR%\Microsoft.NET\Framework64\v4.0.30319\csc.exe
if not exist "%CSC%" set CSC=%WINDIR%\Microsoft.NET\Framework\v4.0.30319\csc.exe
set OUT=%~1
if "%OUT%"=="" set OUT=%~dp0FIFA14.exe
set ICON=
if exist "%~dp0fifa14.ico" set ICON=/win32icon:"%~dp0fifa14.ico"
"%CSC%" /nologo /target:winexe /optimize+ /platform:x64 /out:"%OUT%" %ICON% ^
  /r:System.Windows.Forms.dll /r:System.Drawing.dll /r:System.Web.Extensions.dll /r:System.Core.dll /r:System.Numerics.dll ^
  /r:System.IO.Compression.dll /r:System.IO.Compression.FileSystem.dll ^
  "%~dp0Launcher.cs" "%~dp0Pkg.cs" "%~dp0PkgFormat.cs" "%~dp0PkgKeys.cs" "%~dp0Updater.cs" "%~dp0Install.cs" "%~dp0Teclado.cs"
if errorlevel 1 exit /b %ERRORLEVEL%
rem atalho.exe: becomes "FIFA 14.exe" / "FIFA 14 Launcher.exe" in the folder where the game is installed
for %%D in ("%OUT%") do set OUTDIR=%%~dpD
"%CSC%" /nologo /target:winexe /optimize+ /platform:anycpu /out:"%OUTDIR%atalho.exe" %ICON% ^
  /r:System.Windows.Forms.dll "%~dp0Atalho.cs"
exit /b %ERRORLEVEL%
