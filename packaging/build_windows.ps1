# Build standalone Windows executable for SENSE v5.1.0 (PowerShell 5.1)
Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root

if (-not (Get-Command pyinstaller -ErrorAction SilentlyContinue)) {
    Write-Host "[SENSE] Chưa cài PyInstaller. Cài bằng lệnh sau rồi chạy lại:" -ForegroundColor Yellow
    Write-Host "  python -m pip install pyinstaller" -ForegroundColor Cyan
    exit 1
}

Write-Host "[SENSE] Bắt đầu đóng gói dist\SENSE\SENSE.exe ..." -ForegroundColor Green
pyinstaller --clean --noconfirm "packaging\sense.spec"
if ($LASTEXITCODE -ne 0) {
    Write-Host "[SENSE] Đóng gói thất bại (exit $LASTEXITCODE)." -ForegroundColor Red
    exit $LASTEXITCODE
}

Write-Host "[SENSE] Hoàn tất! Tệp chạy nằm tại: dist\SENSE\SENSE.exe" -ForegroundColor Green
Write-Host "[SENSE] Tùy chọn: mở packaging\sense_installer.iss bằng Inno Setup để tạo bộ cài Setup.exe." -ForegroundColor Cyan
