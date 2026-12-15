# 16-VM 4×4 Mesh 网络、路由与监控基础设施配置指南 (`infra/`)

本目录保存了 **16 台 Proxmox VM（`m3001`–`m3016`，4×4 网格）** 的完整基础设施代码，涵盖：
1. **4×4 Mesh IP 规划、DSCP 策略路由表（XY / YX 双路径）与 `nftables` 对称回程配置**（Ansible 一键下发、重启持久化、一键回滚）
2. **Zabbix 7.0 LTS + Grafana 11 监控栈部署**（Docker Compose）
3. **16 台 VM 的 `zabbix-agent2` 安装、5 秒高频指标模板及 Grafana 看板自动编排**（幂等 Ansible + Python API）
4. **双路径路由与并发带宽验证脚本**

---

## 一、目录结构一览

```text
infra/
├── README.md                                  # 本说明文档
├── ansible/
│   ├── ansible.cfg                            # Ansible 默认配置（key、并发 forks=16）
│   ├── inventory.ini                          # 16 台 VM 清单（管理 IP + grid_row/grid_col）
│   ├── playbooks/
│   │   ├── setup_mesh_dscp.yml                # 一键配置/持久化/回滚 4×4 DSCP 双路径路由
│   │   ├── setup_monitoring.yml               # 一键部署 16 台 zabbix-agent2 + Zabbix/Grafana 看板
│   │   └── install_zabbix_agent2.yml          # 仅部署/修复 16 台 VM 的 zabbix-agent2
│   └── templates/
│       ├── mfrc-mesh-apply.sh.j2              # 单节点路由表(101/102/main) + nftables + loopback 生成模板
│       └── mfrc-mesh-clear.sh.j2              # 单节点一键回滚清理模板
├── scripts/
│   ├── provision_zabbix_grafana.py            # 幂等 Zabbix 5s 模板/主机 + Grafana 16-VM 看板编排
│   ├── verify_mesh_dscp.sh                    # traceroute + ping 校验 XY/YX 双路径及对称回程
│   └── test_iperf_concurrent.sh               # 双路径并发 iperf3 带宽与 NIC 计数验证
└── monitoring-stack/
    ├── docker-compose.yml                     # be0 上的 PostgreSQL + Zabbix 7.0 + Grafana 11 栈
    ├── zabbix_setup.sh                        # 宿主机 Docker & 监控栈初始化脚本
    └── .env.example                           # 密码环境变量模板（复制为 .env 后使用）
```

---

## 二、4×4 Mesh 拓扑与 IP / 网卡规划

16 台 VM 按 4 行 × 4 列排列（`grid_row = r ∈ {1..4}`，`grid_col = c ∈ {1..4}`，节点编号 `uid = (r-1)*4 + c ∈ {1..16}`）：

```text
           Path A (XY, DSCP 10 / ToS 0x28): 向右走到底，再向下走到底
      m3001(1,1) ──▶ m3002(1,2) ──▶ m3003(1,3) ──▶ m3004(1,4)
          │                                            │
          ▼                                            ▼
      m3005(2,1)     m3006(2,2)     m3007(2,3)     m3008(2,4)
          │                                            │
          ▼                                            ▼
      m3009(3,1)     m3010(3,2)     m3011(3,3)     m3012(3,4)
          │                                            │
          ▼                                            ▼
      m3013(4,1) ──▶ m3014(4,2) ──▶ m3015(4,3) ──▶ m3016(4,4)
           Path B (YX, DSCP 12 / ToS 0x30): 向下走到底，再向右走到底
```

### 每台 VM 的 4 张网卡与 Loopback IP 规则
| 接口 | 用途 | IP 规则（节点坐标 `(r, c)`，编号 `uid`） |
| :--- | :--- | :--- |
| `enp6s18` | 管理网（SSH / Ansible / Zabbix Agent） | `10.10.10.(170 + uid)`（即 `m3001=10.10.10.171` … `m3016=10.10.10.186`） |
| `enp6s19` | 数据网出向桥（连接下方 `(r+1, c)` 与右方 `(r, c+1)`） | `10.r.c.1`（`m3016` 无下游不配） |
| `enp6s20` | 数据网北向口（连接上方 `(r-1, c)` 的 `enp6s19`） | `10.(r-1).c.2`（`r > 1` 时存在） |
| `enp6s21` | 数据网西向口（连接左方 `(r, c-1)` 的 `enp6s19`） | `10.r.(c-1).3`（`c > 1` 时存在） |
| `lo` | 节点逻辑标识 IP（由 Ansible 自动配置） | `10.255.0.uid/32`（`10.255.0.1` … `10.255.0.16`） |

> 跳板机 / 控制机 `be0` 管理网地址为 `10.10.10.101`（外网/实验室网 `10.173.248.48`）。

---

## 三、DSCP 双路径策略路由实现原理

由 `ansible/templates/mfrc-mesh-apply.sh.j2` 在每台 VM 上自动生成并生效，包含 5 步：

1. **开启转发与宽松反向路径过滤 (`sysctl`)**
   - `net.ipv4.ip_forward = 1`
   - `rp_filter = 2`（loose mode），避免多路径收发口不同导致内核丢包。
2. **创建 2 条策略路由规则 (`ip rule`)**
   - `fwmark 101 -> lookup table 101`（优先级 101）
   - `fwmark 102 -> lookup table 102`（优先级 102）
3. **写入 3 张路由表（覆盖全部 `10.255.0.1/32`–`10.255.0.16/32`）**
   - **`table 101`（XY 路由 / Path A）**：先按列向东/西走（`tc != c`），列对齐后再按行向南/北走。
   - **`table 102`（YX 路由 / Path B）**：先按行向南/北走（`tr != r`），行对齐后再按列向东/西走。
   - **`main` 表**：默认采用 XY 路由，保障未打标流量（DSCP 0）和 `traceroute` 正常可达。
4. **独立 `nftables` 表（`table ip mfrc_mesh`）实现 DSCP 映射与对称回程**
   - **去程打标（`prerouting` / `output`）**：
     - `ip dscp 10`（ToS `0x28`）→ `meta mark set 101`（走 Path A / XY）
     - `ip dscp 12`（ToS `0x30`）→ `meta mark set 102`（走 Path B / YX）
   - **回程严格沿原路返回（`input` + `output` conntrack）**：
     - 收到 `dscp 10`（XY 过来）的新连接时，记录 `ct mark set 102`；回包自动打上 `dscp 12` + `mark 102` 走 YX 返回（从终点反走 YX 恰好与起点走 XY 经过完全相同的跳！）；
     - 收到 `dscp 12`（YX 过来）的新连接时，记录 `ct mark set 101`；回包走 XY 原路返回。

---

## 四、一步步部署与操作指南

> **前置条件**：以下 Ansible 命令在跳板机 **`be0`** 上执行，且 `~/.ssh/id_ed25519_bats` 已配置好到 `nclab@10.10.10.171–186` 的免密登录及免密 `sudo`。

### 步骤 1：验证 Ansible 连通性
```bash
cd infra/ansible
ansible bats_vms -m ping -o
```

### 步骤 2：配置 4×4 Mesh 路由表、Loopback IP 与 DSCP 策略路由
```bash
cd infra/ansible

# 方式 A：仅运行时生效（重启 VM 后失效，适合临时测试）
ansible-playbook playbooks/setup_mesh_dscp.yml

# 方式 B：生效并持久化（安装 /usr/local/sbin/mfrc-mesh-apply.sh、/etc/sysctl.d/99-mfrc-mesh.conf 与 mfrc-mesh.service）
ansible-playbook playbooks/setup_mesh_dscp.yml -e persist=true

# 一键回滚 / 清理全部路由表、nftables 规则与持久化服务
ansible-playbook playbooks/setup_mesh_dscp.yml -e state=absent
```

### 步骤 3：验证双路径路由与并发带宽
```bash
# 1) 验证 m3001/m3002 -> m3016 的 XY(0x28) 与 YX(0x30) 逐跳路径及对称回程
bash infra/scripts/verify_mesh_dscp.sh

# 2) 验证双路径并发 iperf3 流量是否严格隔离在 enp6s20 (Path A) 与 enp6s21 (Path B)
bash infra/scripts/test_iperf_concurrent.sh
```
预期结果：
- `0x28`（Path A）的 `traceroute` 经过 `m3002 -> m3003 -> m3004 -> m3008 -> m3012 -> m3016`，`m3016` 仅 `enp6s20` 计数增长；
- `0x30`（Path B）的 `traceroute` 经过 `m3005 -> m3009 -> m3013 -> m3014 -> m3015 -> m3016`，`m3016` 仅 `enp6s21` 计数增长。

### 步骤 4：启动 `be0` 上的 Zabbix + Grafana 监控栈（如尚未运行）
```bash
cd infra/monitoring-stack
cp .env.example .env
# 编辑 .env，设置 POSTGRES_PASSWORD 和 GF_SECURITY_ADMIN_PASSWORD
vim .env

docker compose up -d
```
启动后访问：
- **Zabbix Web**：`http://<be0-IP>:8080`
- **Grafana**：`http://<be0-IP>:3000`（已预装 `alexanderzobnin-zabbix-app` 插件，首次需在 Grafana 中添加指向 `http://zabbix-web:8080/api_jsonrpc.php` 的 Zabbix 数据源）

### 步骤 5：一键部署 16 台 VM 的 `zabbix-agent2` 与 Grafana 16-VM 看板
```bash
cd infra/ansible

# 一键幂等部署（Phase 1: 16 台 VM 装配 zabbix-agent2；Phase 2: 自动创建 Zabbix 5s 模板/主机 + Grafana 看板）
ZABBIX_PASS='<你的Zabbix密码>' GRAFANA_PASS='<你的Grafana密码>' \
  ansible-playbook playbooks/setup_monitoring.yml
```
如果只需要重跑 API 编排（更新模板或刷新 Grafana 看板，不重装 Agent）：
```bash
ZABBIX_PASS='<你的Zabbix密码>' GRAFANA_PASS='<你的Grafana密码>' \
  python3 infra/scripts/provision_zabbix_grafana.py
```

该脚本是**完全幂等且隔离**的，不会修改 Zabbix/Grafana 中原有的其他分组或看板，仅维护：
- **Zabbix Host Group**：`BATS-Mesh`（包含 `m3001`–`m3016` 共 16 台主机）
- **Zabbix 5 秒高频模板**：`BATS-Mesh Fast Metrics 5s`（采集 `enp6s18`–`enp6s21` 的 Rx/Tx bps、PPS、丢包率、CPU 利用率，以及 Path 1 / Path 2 逐跳聚合流量）
- **Grafana 看板**：Folder `BATS-Mesh` → Dashboard UID `bats-mesh-16vm`（`http://<be0-IP>:3000/d/bats-mesh-16vm/`）

---

## 五、本机控制端 SSH 跳板配置参考

在你的开发机/本机上运行 `scripts/live_3way_demo.py` 或 `scripts/run_full_benchmark.py` 时，只需在 `~/.ssh/config` 中配置通过 `be0` 跳板访问内网 VM：

```sshconfig
Host be0
    HostName 10.173.248.48
    User nclab
    IdentityFile ~/.ssh/id_ed25519
    ControlMaster auto
    ControlPath ~/.ssh/cm-%C
    ControlPersist 60

Host m3001
    HostName 10.10.10.171
    User nclab
    IdentityFile ~/.ssh/id_ed25519
    ProxyJump be0
# ... m3002 (10.10.10.172) 至 m3016 (10.10.10.186) 同理
```
