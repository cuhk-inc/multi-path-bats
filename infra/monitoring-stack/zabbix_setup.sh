#!/bin/bash
# ./deploy.sh

set -e

GREEN='\033[0;32m'
RED='\033[0;31m'
YELLOW='\033[1;33m'
NC='\033[0m'

echo -e "${GREEN}=== 开始 Zabbix & Grafana 生产级 LTS 自动化部署 ===${NC}"

# 1. 检查系统版本和架构
echo -e "${YELLOW}[1/5] 检查操作系统与 CPU 架构...${NC}"
ARCH=$(uname -m)
OS_TYPE="unknown"
PKG_MGR=""

if [[ -f /etc/debian_version ]]; then
    OS_TYPE="Debian/Ubuntu"
    PKG_MGR="apt-get"
elif [[ -f /etc/redhat-release ]]; then
    OS_TYPE="RHEL/CentOS"
    PKG_MGR="yum"
else
    echo -e "${RED}错误: 仅支持 Debian/Ubuntu 或 RHEL/CentOS 系统。${NC}"
    exit 1
fi

if [[ "$ARCH" == "x86_64" ]]; then
    echo -e "系统: ${OS_TYPE}, 架构: ${GREEN}x86_64 (amd64)${NC} - 完美兼容所有镜像"
elif [[ "$ARCH" == "aarch64" ]]; then
    echo -e "系统: ${OS_TYPE}, 架构: ${GREEN}aarch64 (arm64)${NC} - 将拉取 ARM 兼容镜像"
else
    echo -e "${RED}错误: 不支持的 CPU 架构: $ARCH${NC}"
    exit 1
fi

# 2. 检查并安装基础依赖与 Docker
echo -e "${YELLOW}[2/5] 检查并安装基础依赖 (curl, wget)...${NC}"
if ! command -v curl &> /dev/null || ! command -v wget &> /dev/null; then
    sudo $PKG_MGR update -y >/dev/null 2>&1
    sudo $PKG_MGR install -y curl wget >/dev/null 2>&1
fi

echo -e "${YELLOW}[3/5] 检查 Docker 环境...${NC}"
if ! command -v docker &> /dev/null; then
    echo "Docker 未安装，正在使用官方脚本安装..."
    curl -fsSL https://get.docker.com | sudo bash
    sudo systemctl start docker
    sudo systemctl enable docker
else
    echo -e "${GREEN}Docker 已安装: $(docker --version)${NC}"
fi

# 确保用户在 docker 组中
if ! groups | grep -q docker; then
    sudo usermod -aG docker $USER
    echo -e "${YELLOW}提示: 已将当前用户加入 docker 组。如果稍后命令报错权限不足，请重新登录或运行: newgrp docker${NC}"
fi

# 3. 生成使用绝对 LTS 版本的 docker-compose.yml
echo -e "${YELLOW}[4/5] 生成严格 LTS 版本的 docker-compose.yml...${NC}"
cat << 'EOF' > docker-compose.yml
version: '3.8'

services:
  # --- Zabbix 数据库层 (PostgreSQL 16) ---
  zabbix-db:
    image: postgres:16-alpine
    container_name: zabbix-db
    environment:
      - POSTGRES_USER=zabbix
      - POSTGRES_PASSWORD=${POSTGRES_PASSWORD:?set POSTGRES_PASSWORD in .env}
      - POSTGRES_DB=zabbix
    volumes:
      - ./data/zabbix-pgsql:/var/lib/postgresql/data
    restart: unless-stopped

  # --- Zabbix 核心服务端 (7.0 LTS) ---
  zabbix-server:
    # 镜像名从 server-mysql 改为 server-pgsql
    image: zabbix/zabbix-server-pgsql:ubuntu-7.0-latest
    container_name: zabbix-server
    environment:
      - DB_SERVER_HOST=zabbix-db
      - POSTGRES_USER=zabbix
      - POSTGRES_PASSWORD=${POSTGRES_PASSWORD:?set POSTGRES_PASSWORD in .env}
      - POSTGRES_DB=zabbix
    ports:
      - "10051:10051"
    depends_on:
      - zabbix-db
    restart: unless-stopped

  # --- Zabbix Web 前端 (7.0 LTS) ---
  zabbix-web:
    # 镜像名从 web-nginx-mysql 改为 web-nginx-pgsql
    image: zabbix/zabbix-web-nginx-pgsql:ubuntu-7.0-latest
    container_name: zabbix-web
    environment:
      - DB_SERVER_HOST=zabbix-db
      - POSTGRES_USER=zabbix
      - POSTGRES_PASSWORD=${POSTGRES_PASSWORD:?set POSTGRES_PASSWORD in .env}
      - POSTGRES_DB=zabbix
      - ZBX_SERVER_HOST=zabbix-server
      - PHP_TZ=Asia/Hong_Kong
    ports:
      - "8080:8080"
    depends_on:
      - zabbix-server
    restart: unless-stopped

  # --- Grafana 可视化 (LTS) ---
  grafana:
    image: grafana/grafana:11.6.15
    container_name: grafana
    ports:
      - "3000:3000"
    environment:
      - GF_SECURITY_ADMIN_PASSWORD=${GF_SECURITY_ADMIN_PASSWORD:-change_me}
      - GF_INSTALL_PLUGINS=alexanderzobnin-zabbix-app 6.4.0
    volumes:
      - ./data/grafana:/var/lib/grafana
    restart: unless-stopped
EOF

mkdir -p ./data/zabbix-mysql ./data/grafana

# 4. 启动服务
echo -e "${YELLOW}[5/5] 正在拉取镜像并启动服务...${NC}"
if command -v docker-compose &> /dev/null; then
    docker-compose up -d
else
    docker compose up -d
fi

echo -e "${GREEN}=== 部署完成! ===${NC}"
echo "Zabbix Web 界面 (6.0 LTS): http://<你的IP>:8080 (默认账号: Admin / zabbix)"
echo "Grafana 界面 (10.4 LTS):   http://<你的IP>:3000 (默认账号: admin / admin)"
