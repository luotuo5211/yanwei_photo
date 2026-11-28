@echo off
chcp 65001 >nul
cd /d "%~dp0"
set GIT_TERMINAL_PROMPT=0

echo ============================================
echo   产品图册 一键更新并发布
echo ============================================
echo.

where python >nul 2>nul
if errorlevel 1 (
  echo [错误] 没有找到 python，请先安装 Python 并勾选 Add to PATH
  pause
  exit /b 1
)

if not exist photos mkdir photos

echo === 第 1 步：生成缩略图 / 预览图 / manifest.json ===
python build_gallery.py
if errorlevel 1 (
  echo.
  echo [错误] 图片处理失败，请看上面的报错信息
  pause
  exit /b 1
)
echo.

echo === 第 2 步：提交到 Git ===
git add -A
git diff --cached --quiet
if errorlevel 1 (
  git commit -m "更新图册 %date% %time%"
) else (
  echo 没有变化，跳过提交
)
echo.

echo === 第 3 步：推送到 GitHub ===
git push origin main
if errorlevel 1 (
  echo.
  echo [错误] 推送失败：请检查网络，或确认电脑上已登录 GitHub 账号
  pause
  exit /b 1
)

echo.
echo ============================================
echo   完成！约 1-2 分钟后网站自动更新：
echo   https://luotuo5211.github.io/yanwei_photo/
echo ============================================
pause
