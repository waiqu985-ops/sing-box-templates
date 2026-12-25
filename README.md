# sing-box-templates

通用 [sing-box](https://sing-box.sagernet.org/) 单一基础配置模板与跨平台配置生成工具仓库，兼容 **sing-box 1.14+**（推荐 **1.15+** 以启用原生 `tun` stack）。

只维护一份通用模板 `config_template/config_template.json`，由 `update_singbox.py` 结合订阅节点与本地自定义直连规则，按目标平台生成不同形态的最终配置（避免在模板中硬编码平台路径、入站差异或个人配置）。

## 文件说明

| 文件 | 说明 |
| --- | --- |
| `config_template/config_template.json` | 唯一通用基础模板（包含 `tun-in` 与 `mixed-in` 端口 `2080`，`custom_direct` 使用跨平台相对路径） |
| `config_template/custom_direct.json` | 自定义直连域名规则集示例模板（默认空规则 `rules: []`） |
| `update_singbox.py` | 零依赖 Python 3 配置生成脚本，负责拉取订阅、节点过滤、平台裁剪、语法校验、容器重载与路由器 SSH 部署 |
| `.env.example` | 环境变量配置示例（复制为 `.env` 使用，`.env` 已在 `.gitignore` 中忽略） |

## 目标平台 Profile

| Profile | 适用场景 | 入站配置 | `custom_direct` 形态 | API 监听 (`:9999`) | 默认输出 |
| --- | --- | --- | --- | --- | --- |
| `router` | OpenWrt / 旁路由 / 双机 HA 全局 TUN | 保留 `tun-in` + `mixed-in`（可按环境变量注入 `route_exclude_address` 与防套娃 `source_ip_cidr` 直连规则） | `local`（运行目录绝对路径，支持热重载） | `ROUTER_API_LISTEN` 或按目标节点 `ROUTER_SSH_TARGETS` / `ROUTER_SSH_TARGET` 自动推导（否则 `127.0.0.1`） | `/tmp/config_router.json` |
| `mixed` | Docker / 服务器本地代理端口 | 移除 `tun-in`，仅留 `mixed-in` | `local`（容器内绝对路径，支持热重载） | `MIXED_API_LISTEN`（默认 `0.0.0.0`） | `./config.json` |
| `client` | Windows / macOS / iOS / Android 单文件导入 | 默认保留 `tun-in` + `mixed-in`（可用 `--mixed` 移除 `tun-in`） | **`inline`**（直接内联 `rules`，零外部文件依赖，兼容 GUI 沙盒） | `CLIENT_API_LISTEN`（默认 `127.0.0.1`） | `./config_client.json` |

## `update_singbox.py` 使用说明

### 1. 准备 `.env`

```bash
cp .env.example .env
# 编辑 .env，至少填写 SUB_URL（sing-box 格式订阅 URL 或本地 JSON 文件路径）
```

> 脚本纯 Python 3 标准库实现，无第三方依赖；运行后若 `./rules/custom_direct.json` 不存在会自动初始化为空规则文件。

### 2. 常用命令

```bash
# 生成 Docker / 服务器 mixed 配置（自动校验并对 sing-box 容器发送 SIGHUP 热重载）
python3 update_singbox.py mixed

# 仅生成 OpenWrt 路由器配置
python3 update_singbox.py router

# 生成并经 SSH Agent（或 ROUTER_SSH_KEY）同步规则集与配置到路由器（支持双机 HA 先备后主串行部署）
python3 update_singbox.py router --deploy

# 同时生成 mixed 与 router 并部署到路由器
python3 update_singbox.py all --deploy

# 生成跨平台单文件客户端配置（inline custom_direct，含 tun-in）
python3 update_singbox.py client -o ~/Downloads/sing-box-client.json

# 生成仅 mixed-in 的跨平台单文件客户端配置
python3 update_singbox.py client --mixed -o ~/Downloads/sing-box-mixed.json
```

### 3. 常用参数

| 参数 | 说明 |
| --- | --- |
| `-t, --template` | 临时覆盖模板 URL 或本地路径（默认优先用仓库内 `config_template/config_template.json`） |
| `-o, --output` | 临时覆盖输出文件路径 |
| `-r, --reload` | 覆盖容器重载方式：`none` / `sighup` / `restart` |
| `--tun` / `--mixed` | 强制保留或移除 `tun-in`（覆盖 profile 默认行为） |
| `--custom-direct-mode` | 覆盖 `custom_direct` 形态：`local` / `relative` / `inline` |
| `--deploy` | `router` 生成后通过 SSH 串行部署到 `ROUTER_SSH_TARGETS` / `ROUTER_SSH_TARGET`（双机配合 `ROUTER_VIP` 自动先备后主，先远端 `sing-box check` 再备份替换重启并校验存活） |
| `--force` | 内容无变化时仍强制写入并重载/部署 |
| `--dry-run` | 仅拉取合并与校验，不写入也不重载/部署 |
| `--skip-check` | 跳过 `sing-box check` 校验（无本机 `sing-box` 且未运行 Docker 容器时也会自动跳过并提示） |

### 4. 双机 HA 路由器滚动部署与动态规则注入

当使用 `router` Profile 时，可通过 `.env` 或环境变量按需注入以下能力（不污染通用模板）：

| 环境变量 | 作用 |
| --- | --- |
| `ROUTER_SSH_TARGETS` | 逗号分隔的多台路由器 SSH 目标（优先于 `ROUTER_SSH_TARGET`），逐台串行部署 |
| `ROUTER_VIP` | 高可用虚拟 IP；多目标部署时脚本自动探测 VIP 归属，按 **Backup → Master** 顺序滚动发布（未设置时按配置顺序部署并给出提示） |
| `ROUTER_ROUTE_EXCLUDE_ADDRESS` | 逗号分隔 CIDR，自动写入 `tun-in.route_exclude_address`（避免 TUN 劫持内网/对端网段） |
| `ROUTER_BYPASS_SOURCE_CIDRS` | 逗号分隔 CIDR，自动在 `ip_is_private -> Direct` 后插入 `{"source_ip_cidr": [...], "outbound": "Direct"}`（防止双机之间互相套娃） |

部署流程保证单节点故障不波及全网：
1. 每台路由器独立深拷贝并推导各自的 `:9999` 管理面板 API 监听地址（未显式设置 `ROUTER_API_LISTEN` 时）。
2. 先同步 `custom_direct.json`，再上传临时配置执行 `sing-box check`，通过后备份 `.bak` 并原子替换。
3. 重启前写入 `/tmp/singbox-reloading` 标记，重启后若存在可执行 `/usr/local/sbin/direct-bypass.sh` 则自动调用并清理标记。
4. 强校验 `sing-box` 进程与 `tun0` 接口 `UP` 状态；任一节点失败立即中止后续节点部署。

### 5. 脚本内置优化

- **空地区 `urltest` 自动降级**：当订阅不含某地区节点（如 `JP_Auto`/`KR_Auto`/`TW_Auto` 未匹配到节点）时，脚本自动将其转为仅引用 `["Proxy_Auto"]` 的 `selector`，避免 sing-box 展开回退组对全部节点重复发起并发测速；未来订阅新增对应地区节点后会自动恢复为 `urltest`。
- **自动校验与原子替换**：写入前生成临时文件执行 `sing-box check`（优先使用本机 `sing-box` 或运行中的 Docker 容器），通过后备份 `.bak` 并原子 `os.replace`。
- **模板自动定位**：脚本在仓库内运行时默认读取 `config_template/config_template.json`；若单独拷贝到服务器部署目录，可通过 `TEMPLATE_URL` 指定来源（未设置时回退到本仓库 `main` 分支 raw 地址）。

## 核心特性

- **DNS 分流与并发竞速**
  - 广告域名（`geosite_category-ads`）直接返回 `NXDOMAIN`。
  - 本地域名后缀（`localhost`、`local`、`lan`、`home.arpa`）及自定义直连规则集（`custom_direct`）走 `Local_DNS`。
  - 国内域名（`geosite_cn`）的 `A`/`AAAA` 查询通过阿里 DNS（`223.5.5.5`）与腾讯 DNS（`119.29.29.29`）并发竞速（`evaluate` + `respond` + `race`），其他记录类型回退 `Ali_UDP`。
  - 海外域名经代理走 `Cloudflare_DoH`（通过 `hosts_fix` 预定义纯 IPv4 DoH 地址，避免解析死循环与仅 IPv4 节点建连失败）。
  - 启用 `optimistic` 与 `store_dns`，不设全局 `prefer_ipv4`：直连域名（本地、`custom_direct`、国内、Apple、Microsoft CN、Spotify）保留原生 `A`/`AAAA` 双栈解析；代理侧域名（`global` 模式、Spotify 网页端、海外及未命中域名）的 `AAAA` 查询返回空 `NOERROR`，兼容双栈与仅 IPv4 混合节点。
- **出站分组与自动过滤**
  - 提供总入口 `Default_Outbound`、全局自动测速 `Proxy_Auto`、手动选择 `Proxy`、香港手动选择 `Proxy_HK`，以及 `HK/SG/US/JP/KR/TW_Auto` 六个地区自动测速组。
  - 按常见场景提供策略组：`AI`（默认 `US_Auto`）、`Games`、`Apple`、`Youtube`、`Google`、`Microsoft`、`Spotify`、`HK_Sites`、`CN_Sites`、`No_Match`。
  - 所有 `{all}` 动态分组均内置 `exclude` 过滤，自动排除流量/到期/官网等信息节点。
- **路由与性能优化**
  - 启用 `sniff`、`hijack-dns`，私有 IP、STUN、UDP `3478/41641`、BitTorrent 默认直连；`custom_direct` 在规则模式下优先直连（高于广告拦截、QUIC 屏蔽及其他域名规则集）。
  - 仅对代理流量屏蔽 `quic`（`action: "reject"`），放行国内（`geosite_cn`）、Apple、Microsoft CN 及 Spotify 直连流量的 QUIC。不在路由层 `sniff` 之后拦截 `ip_version: 6`（否则 TUN/Mixed 完成 TCP 握手后断开会破坏 Happy Eyeballs 回退导致双栈客户端硬断连）；仅 IPv4 节点的兼容通过 DNS 层对代理域名返回空 `AAAA` 实现（若局域网使用外部独立 DNS 绕过 sing-box DNS，需在该外部 DNS 的海外组做同样处理）。
  - 优先匹配域名规则集，未命中时再执行 `resolve` 匹配 GeoIP 规则集。
  - 远程规则集采用 [MetaCubeX/meta-rules-dat](https://github.com/MetaCubeX/meta-rules-dat) 二进制 `.srs`，通过 `RuleSet_Download` HTTP 客户端每 3 天自动更新。
- **内置管理面板**
  - `services` API 默认监听 `127.0.0.1:9999`（无默认密钥），自动拉取并每日更新官方 `sing-box-dashboard`。

## 自定义直连域名（`custom_direct.json`）

按 sing-box Headless Rule 格式维护（默认路径 `./rules/custom_direct.json`，不会提交到 Git）：

```json
{
  "version": 3,
  "rules": [
    {
      "domain": [
        "example.com"
      ],
      "domain_suffix": [
        ".example.org"
      ],
      "domain_keyword": [
        "internal-keyword"
      ]
    }
  ]
}
```

- **Linux / OpenWrt / Docker（`local`）**：修改保存后 sing-box 自动热重载，无需重启。
- **Windows / macOS / iOS / Android GUI（`inline`）**：由 `update_singbox.py client` 内联进单文件配置，修改后需重新运行脚本生成。

## 维护规范

1. **禁止包含个性化内容**：模板、默认 `custom_direct.json`、`update_singbox.py` 及 `.env.example` 中不得写入个人域名、特定服务器/节点关键词、密钥、私有 IP 映射、硬编码 SSH 目标或个人专属业务端口规则。
2. **单一模板维护**：只维护 `config_template/config_template.json`；平台差异（是否移除 `tun-in`、API 监听地址、`custom_direct` 采用 `local` / `relative` / `inline`）一律由 `update_singbox.py` 处理。
3. **格式与校验**：模板统一使用 2 空格 JSON 缩进与 UTF-8 编码（末尾保留换行），修改后确认所有 `outbounds`、`dns.servers`、`rule_set` 引用完整且无冗余。
4. **个性化扩展建议**：个人直连域名维护在本地 `rules/custom_direct.json`；特定节点分流或额外监听端口建议在生成阶段通过脚本覆写注入，或在本地私有分支维护。
5. **路由层 IPv6 禁忌**：禁止在 `route.rules` 的 `action: "sniff"` 之后对 `ip_version: 6` 添加 `action: "reject"` 规则，否则会先完成 TCP 三次握手再中途重置连接，导致双栈客户端无法回退 IPv4。
