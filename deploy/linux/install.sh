#!/usr/bin/env bash
# 把 vidparse 注册为 systemd 系统服务（开机自启、崩溃自动重拉）。
# 用法：sudo bash deploy/linux/install.sh
set -euo pipefail

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SERVICE="vidparse"
UNIT="/etc/systemd/system/${SERVICE}.service"
PY="${APP_DIR}/.venv/bin/python"
RUN_USER="${SUDO_USER:-$(id -un)}"

if [ "$(id -u)" -ne 0 ]; then
  echo "需要 root：sudo bash deploy/linux/install.sh" >&2
  exit 1
fi
command -v python3 >/dev/null || { echo "缺少 python3，请先安装 python3-venv" >&2; exit 1; }

echo "==> 项目目录 ${APP_DIR}"
echo "==> 运行用户 ${RUN_USER}"

if [ ! -x "$PY" ]; then
  echo "==> 创建虚拟环境"
  python3 -m venv "${APP_DIR}/.venv"
  "${APP_DIR}/.venv/bin/pip" install --upgrade pip -q
fi

echo "==> 安装依赖"
"${APP_DIR}/.venv/bin/pip" install -q -r "${APP_DIR}/requirements.txt"

if [ ! -d "${APP_DIR}/engine/xhs" ] && command -v git >/dev/null; then
  echo "==> 拉取小红书引擎（失败不影响其他站点）"
  git clone --depth 1 https://github.com/JoeanAmier/XHS-Downloader "${APP_DIR}/engine/xhs" || true
  if [ -f "${APP_DIR}/engine/xhs/requirements.txt" ]; then
    "${APP_DIR}/.venv/bin/pip" install -q -r "${APP_DIR}/engine/xhs/requirements.txt" || true
  fi
fi

if [ ! -f "${APP_DIR}/config.env" ]; then
  cp "${APP_DIR}/config.example.env" "${APP_DIR}/config.env"
  echo "==> 已按模板生成 config.env，请设置 VIDPARSE_PASS 后重启服务"
fi

mkdir -p "${APP_DIR}/downloads" "${APP_DIR}/logs"
chown -R "${RUN_USER}" "${APP_DIR}/downloads" "${APP_DIR}/logs" 2>/dev/null || true

echo "==> 写入 ${UNIT}"
sed -e "s|__APP_DIR__|${APP_DIR}|g" \
    -e "s|__PYTHON__|${PY}|g" \
    -e "s|__USER__|${RUN_USER}|g" \
    -e "s|__GROUP__|$(id -gn "${RUN_USER}")|g" \
    "${APP_DIR}/deploy/vidparse.service" > "${UNIT}"

systemctl daemon-reload
systemctl enable --now "${SERVICE}"
sleep 1
systemctl --no-pager --lines=12 status "${SERVICE}" || true

echo
echo "已安装。"
echo "  访问地址   journalctl -u ${SERVICE} -n 30 | grep 访问"
echo "  实时日志   journalctl -u ${SERVICE} -f"
echo "  重启服务   systemctl restart ${SERVICE}"
echo "  停止服务   systemctl stop ${SERVICE}"
echo "  卸载服务   sudo bash ${APP_DIR}/deploy/linux/uninstall.sh"
