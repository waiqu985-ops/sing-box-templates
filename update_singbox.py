#!/usr/bin/env python3
import argparse
import copy
import ipaddress
import json
import os
import posixpath
import re
import shlex
import shutil
import socket
import subprocess
import sys
import time
import urllib.request

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DEFAULT_LOCAL_TEMPLATE = os.path.join(BASE_DIR, "config_template", "config_template.json")
DEFAULT_REMOTE_TEMPLATE = (
    "https://raw.githubusercontent.com/waiqu985-ops/sing-box-templates/"
    "refs/heads/main/config_template/config_template.json"
)
DEFAULT_CONTAINER_NAME = "sing-box"
DEFAULT_CONTAINER_CONFIG_DIR = "/etc/sing-box"
DEFAULT_ROUTER_CONFIG_PATH = "/etc/sing-box/config.json"
DEFAULT_ROUTER_CUSTOM_DIRECT_PATH = "/etc/sing-box/rules/custom_direct.json"

PROXY_TYPES = {
    "vless", "vmess", "hysteria2", "hysteria", "tuic",
    "shadowsocks", "trojan", "anytls", "shadowtls",
    "socks", "http", "ssh",
}


def load_dotenv(env_path):
    """零依赖加载 .env 文件，已存在的系统环境变量优先。"""
    if not os.path.isfile(env_path):
        return
    with open(env_path, "r", encoding="utf-8") as f:
        for raw_line in f:
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            if line.startswith("export "):
                line = line[7:].strip()
            key, val = line.split("=", 1)
            key, val = key.strip(), val.strip()
            if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", "\""):
                val = val[1:-1]
            if key:
                os.environ.setdefault(key, val)


def get_default_template():
    explicit = os.getenv("TEMPLATE_URL", "").strip()
    if explicit:
        return explicit
    if os.path.isfile(DEFAULT_LOCAL_TEMPLATE):
        return DEFAULT_LOCAL_TEMPLATE
    return DEFAULT_REMOTE_TEMPLATE


def get_profiles():
    container_dir = os.getenv("CONTAINER_CONFIG_DIR", "").strip() or DEFAULT_CONTAINER_CONFIG_DIR
    mixed_output = os.getenv("MIXED_OUTPUT", "").strip() or os.path.join(BASE_DIR, "config.json")
    router_output = os.getenv("ROUTER_OUTPUT", "").strip() or "/tmp/config_router.json"
    client_output = os.getenv("CLIENT_OUTPUT", "").strip() or os.path.join(BASE_DIR, "config_client.json")
    return {
        "mixed": {
            "output": mixed_output,
            "reload_mode": "sighup",
            "inbound_mode": "mixed",
            "custom_direct_mode": "local",
            "container_dir": container_dir,
        },
        "router": {
            "output": router_output,
            "reload_mode": "none",
            "inbound_mode": "tun",
            "custom_direct_mode": "local",
            "container_dir": container_dir,
        },
        "client": {
            "output": client_output,
            "reload_mode": "none",
            "inbound_mode": "tun",
            "custom_direct_mode": "inline",
            "container_dir": container_dir,
        },
    }


def parse_args():
    parser = argparse.ArgumentParser(
        description="基于单一 config_template.json 模板与订阅节点，生成各平台 sing-box 配置。",
        formatter_class=argparse.RawTextHelpFormatter,
        epilog=(
            "示例:\n"
            "  python3 update_singbox.py mixed                      # 生成 Docker/代理端口配置（去除 tun-in）\n"
            "  python3 update_singbox.py router                     # 生成路由器 TUN 配置到 /tmp/config_router.json\n"
            "  python3 update_singbox.py router --deploy            # 生成并通过 SSH 部署到路由器\n"
            "  python3 update_singbox.py all --deploy               # 同时生成 mixed 与 router 并部署路由器\n"
            "  python3 update_singbox.py client                     # 生成跨平台单文件配置（inline custom_direct，含 tun-in）\n"
            "  python3 update_singbox.py client --mixed -o app.json # 生成仅 mixed-in 的跨平台单文件配置\n"
        ),
    )
    parser.add_argument("profile", choices=("mixed", "router", "client", "all"), help="目标配置类型")
    parser.add_argument("-t", "--template", help="临时覆盖模板 URL 或本地路径")
    parser.add_argument("-o", "--output", help="临时覆盖输出文件路径")
    parser.add_argument("-r", "--reload", choices=("none", "sighup", "restart"), help="临时覆盖容器重载方式")
    mode_group = parser.add_mutually_exclusive_group()
    mode_group.add_argument("--tun", action="store_true", help="保留 tun-in + mixed-in（client 默认开启）")
    mode_group.add_argument("--mixed", action="store_true", help="移除 tun-in，仅保留 mixed-in")
    parser.add_argument(
        "--custom-direct-mode",
        choices=("local", "relative", "inline"),
        help="覆盖 custom_direct 规则集形态（local=绝对路径, relative=相对路径, inline=内联单文件）",
    )
    parser.add_argument("--deploy", action="store_true", help="生成 router 配置后通过 SSH 串行部署（双机自动先备后主）到 ROUTER_SSH_TARGETS / ROUTER_SSH_TARGET")
    parser.add_argument("--force", action="store_true", help="即使内容无变化也强制写入并重载/部署")
    parser.add_argument("--dry-run", action="store_true", help="仅拉取合并与校验，不写入也不重载/部署")
    parser.add_argument("--skip-check", action="store_true", help="跳过 sing-box check 语法校验")
    return parser.parse_args()


def load_json(source):
    if source.startswith(("http://", "https://")):
        req = urllib.request.Request(
            source,
            headers={
                "User-Agent": "sing-box/1.15.0",
                "Cache-Control": "no-cache, no-store, must-revalidate",
                "Pragma": "no-cache",
            },
        )
        with urllib.request.urlopen(req, timeout=15) as resp:
            return json.loads(resp.read().decode("utf-8"))
    with open(source, "r", encoding="utf-8") as f:
        return json.load(f)


def run_cmd(cmd, timeout=30, input_text=None):
    return subprocess.run(cmd, input=input_text, capture_output=True, text=True, timeout=timeout)


def get_custom_direct_local_path():
    explicit = os.getenv("CUSTOM_DIRECT_LOCAL_PATH", "").strip()
    if explicit:
        return os.path.expanduser(explicit)
    return os.path.join(BASE_DIR, "rules", "custom_direct.json")


def ensure_custom_direct_file():
    """确保本地 custom_direct.json 存在且为合法 JSON，返回 (文本内容, 解析对象)。"""
    cd_path = get_custom_direct_local_path()
    os.makedirs(os.path.dirname(cd_path), exist_ok=True)
    if not os.path.isfile(cd_path):
        default_data = {"version": 3, "rules": []}
        default_content = json.dumps(default_data, ensure_ascii=False, indent=2) + "\n"
        with open(cd_path, "w", encoding="utf-8") as f:
            f.write(default_content)
        os.chmod(cd_path, 0o644)
        print(f"[+] 已初始化自定义直连规则文件: {cd_path}")
        return default_content, default_data

    with open(cd_path, "r", encoding="utf-8") as f:
        content = f.read()
    try:
        data = json.loads(content)
    except json.JSONDecodeError as e:
        raise RuntimeError(f"{cd_path} JSON 语法错误: {e}") from e
    if not isinstance(data, dict) or not isinstance(data.get("rules"), list):
        raise RuntimeError(f"{cd_path} 缺少有效的 rules 数组字段")
    return content, data


def apply_inbound_mode(template, inbound_mode):
    """按目标模式保留或移除 tun-in。"""
    inbounds = template.get("inbounds") or []
    if inbound_mode == "mixed":
        filtered = [ib for ib in inbounds if ib.get("type") != "tun" and ib.get("tag") != "tun-in"]
        if not filtered:
            raise RuntimeError("移除 tun-in 后没有剩余有效 inbound。")
        template["inbounds"] = filtered
        print("[+] 入站模式: mixed（已移除 tun-in）")
    else:
        print("[+] 入站模式: tun（保留 tun-in + mixed-in）")


def normalize_custom_direct_ruleset(template, custom_direct_data, cd_mode, container_dir):
    """按目标平台改写 custom_direct 规则集：local（绝对路径）/ relative（相对路径）/ inline（单文件内联）。"""
    runtime_path = (
        os.getenv("CUSTOM_DIRECT_RUNTIME_PATH", "").strip()
        or posixpath.join(container_dir, "rules", "custom_direct.json")
    )
    rule_sets = template.get("route", {}).get("rule_set") or []
    found = False
    for i, rs in enumerate(rule_sets):
        if rs.get("tag") != "custom_direct":
            continue
        found = True
        if cd_mode == "inline":
            rule_sets[i] = {
                "tag": "custom_direct",
                "type": "inline",
                "rules": custom_direct_data.get("rules", []),
            }
            print("[+] custom_direct 模式: inline（已内联进配置，零外部文件依赖）")
        elif cd_mode == "relative":
            rule_sets[i] = {
                "tag": "custom_direct",
                "type": "local",
                "format": "source",
                "path": "custom_direct.json",
            }
            print("[+] custom_direct 模式: relative（path=custom_direct.json）")
        else:
            rule_sets[i] = {
                "tag": "custom_direct",
                "type": "local",
                "format": "source",
                "path": runtime_path,
            }
            print(f"[+] custom_direct 模式: local（path={runtime_path}）")
    if not found:
        print("[!] 提示: 当前模板未包含 custom_direct 规则集。")


def parse_csv_env(var_name, fallback=""):
    raw = os.getenv(var_name, "").strip() or fallback
    return [item.strip() for item in raw.split(",") if item.strip()]


def get_router_ssh_targets():
    targets = parse_csv_env("ROUTER_SSH_TARGETS")
    if targets:
        return targets
    return parse_csv_env("ROUTER_SSH_TARGET")


def apply_router_ha_rules(template):
    """按环境变量为 router profile 动态注入 TUN route_exclude_address 与防套娃 source_ip_cidr 直连规则。"""
    exclude_addrs = parse_csv_env("ROUTER_ROUTE_EXCLUDE_ADDRESS")
    if exclude_addrs:
        for ib in template.get("inbounds") or []:
            if ib.get("type") == "tun" or ib.get("tag") == "tun-in":
                ib["route_exclude_address"] = exclude_addrs
                print(f"[+] router TUN route_exclude_address: {', '.join(exclude_addrs)}")

    bypass_cidrs = parse_csv_env("ROUTER_BYPASS_SOURCE_CIDRS")
    if bypass_cidrs:
        route = template.setdefault("route", {})
        rules = route.get("rules") or []
        bypass_rule = {"source_ip_cidr": bypass_cidrs, "outbound": "Direct"}
        rules = [r for r in rules if r != bypass_rule]
        idx = 0
        for i, r in enumerate(rules):
            if r.get("ip_is_private") is True and r.get("outbound") == "Direct":
                idx = i + 1
                break
        rules.insert(idx, bypass_rule)
        route["rules"] = rules
        print(f"[+] router 防套娃 source_ip_cidr 直连: {', '.join(bypass_cidrs)}")


def resolve_router_api_listen(ssh_target=None):
    """解析路由器管理面板 API (:9999) 监听地址。"""
    explicit = os.getenv("ROUTER_API_LISTEN", "").strip()
    if explicit:
        return explicit
    target = (ssh_target or "").strip()
    if not target:
        targets = get_router_ssh_targets()
        target = targets[0] if targets else ""
    if not target:
        print("[!] 提示: 未设置 ROUTER_API_LISTEN 或 ROUTER_SSH_TARGETS/ROUTER_SSH_TARGET，router API 监听回退为 127.0.0.1")
        return "127.0.0.1"
    host = target.rsplit("@", 1)[-1].strip("[]")
    try:
        ipaddress.ip_address(host)
        return host
    except ValueError:
        try:
            return socket.gethostbyname(host)
        except OSError as e:
            raise RuntimeError(f"无法解析路由器地址 {host} 以设置 API 监听 IP: {e}") from e


def normalize_api_service_listen(template, profile_name, ssh_target=None, verbose=True):
    """按运行环境设置 9999 API 监听地址。"""
    if profile_name == "mixed":
        api_listen = os.getenv("MIXED_API_LISTEN", "").strip() or "0.0.0.0"
    elif profile_name == "router":
        api_listen = resolve_router_api_listen(ssh_target=ssh_target)
    elif profile_name == "client":
        api_listen = os.getenv("CLIENT_API_LISTEN", "").strip() or "127.0.0.1"
    else:
        return
    for svc in template.get("services") or []:
        if svc.get("type") == "api" and svc.get("listen_port") == 9999:
            svc["listen"] = api_listen
            if verbose:
                print(f"[+] 管理面板 API (:9999) 监听地址: {api_listen}")


def build_config(template, sub_data, profile_name, inbound_mode, cd_mode, custom_direct_data, container_dir):
    apply_inbound_mode(template, inbound_mode)
    if profile_name == "router":
        apply_router_ha_rules(template)
    normalize_custom_direct_ruleset(template, custom_direct_data, cd_mode, container_dir)
    normalize_api_service_listen(template, profile_name)

    template_tags = {o["tag"] for o in template.get("outbounds", []) if o.get("tag")}
    node_outbounds = []
    seen_tags = set(template_tags)

    for o in sub_data.get("outbounds", []):
        tag = o.get("tag")
        if o.get("type") in PROXY_TYPES and tag and tag not in seen_tags:
            node_outbounds.append(o)
            seen_tags.add(tag)

    if not node_outbounds:
        raise RuntimeError("未能在订阅中匹配到有效的代理节点")

    node_tags = [o["tag"] for o in node_outbounds]
    print(f"[+] 成功解析到 {len(node_tags)} 个有效节点。")

    for outbound in template.get("outbounds", []):
        tag = outbound.get("tag", "")
        if isinstance(outbound.get("outbounds"), list) and "{all}" in outbound["outbounds"]:
            matched = node_tags.copy()
            for f in outbound.get("filter") or []:
                keywords = [k for k in f.get("keywords", []) if k]
                if not keywords:
                    continue
                regex = re.compile("|".join(keywords), re.IGNORECASE)
                if f.get("action") == "include":
                    matched = [t for t in matched if regex.search(t)]
                elif f.get("action") == "exclude":
                    matched = [t for t in matched if not regex.search(t)]

            if not matched:
                if outbound.get("type") == "urltest" and tag != "Proxy_Auto" and "Proxy_Auto" in template_tags:
                    outbound["type"] = "selector"
                    outbound["outbounds"] = ["Proxy_Auto"]
                    for k in ("url", "interval", "tolerance", "idle_timeout", "default", "filter"):
                        outbound.pop(k, None)
                    print(f"[!] 提示: 自动测速组 {tag} 未匹配到节点，已转为指向 Proxy_Auto 的 selector（避免重复并发测速）")
                    continue
                fallback = "Direct" if tag in ("Proxy", "Proxy_Auto") else "Proxy"
                matched = [fallback]
                print(f"[!] 提示: 策略组 {tag} 未匹配到节点，已回退到 {fallback}")

            idx = outbound["outbounds"].index("{all}")
            outbound["outbounds"][idx:idx + 1] = matched
            outbound["outbounds"] = list(dict.fromkeys(outbound["outbounds"]))

        outbound.pop("filter", None)

    template["outbounds"].extend(node_outbounds)
    return template


def is_docker_container_running(container_name):
    if not shutil.which("docker"):
        return False
    try:
        res = run_cmd(["docker", "inspect", "-f", "{{.State.Running}}", container_name], timeout=5)
        return res.returncode == 0 and res.stdout.strip() == "true"
    except Exception:
        return False


def validate_config(staging_path, container_staging_path, container_name, cd_mode, skip_check=False):
    if skip_check:
        print("[!] 已指定 --skip-check，跳过 sing-box check。")
        return

    sing_box_bin = shutil.which("sing-box")
    if sing_box_bin and cd_mode != "local":
        print(f"[+] 正在使用本机 sing-box 校验配置: {staging_path}")
        res = run_cmd([sing_box_bin, "check", "-c", staging_path])
    elif is_docker_container_running(container_name) and container_staging_path:
        print(f"[+] 正在容器 {container_name} 内校验配置: {container_staging_path}")
        res = run_cmd(["docker", "exec", container_name, "sing-box", "check", "-c", container_staging_path])
    elif sing_box_bin:
        print(f"[+] 正在使用本机 sing-box 校验配置: {staging_path}")
        res = run_cmd([sing_box_bin, "check", "-c", staging_path])
    else:
        print("[!] 未检测到本机 sing-box 或运行中的 Docker 容器，已跳过语法校验（可用 --skip-check 消除此提示）。")
        return

    if res.returncode != 0:
        raise RuntimeError(f"sing-box check 校验失败:\n{(res.stderr or res.stdout).strip()}")
    print("[+] 配置语法校验通过。")


def reload_container(mode, container_name):
    if mode == "none":
        return
    if mode == "sighup":
        print(f"[+] 正在向容器 {container_name} 发送 SIGHUP 热重载配置...")
        res = run_cmd(["docker", "kill", "-s", "HUP", container_name], timeout=15)
    elif mode == "restart":
        print(f"[+] 正在重启容器 {container_name}...")
        res = run_cmd(["docker", "restart", container_name], timeout=60)
    else:
        raise ValueError(f"不支持的重载模式: {mode}")

    if res.returncode != 0:
        raise RuntimeError(f"容器重载/重启失败:\n{(res.stderr or res.stdout).strip()}")

    time.sleep(2)
    inspect = run_cmd(["docker", "inspect", "-f", "{{.State.Running}}", container_name], timeout=10)
    if inspect.returncode != 0 or inspect.stdout.strip() != "true":
        raise RuntimeError(f"容器 {container_name} 重载后未运行，请检查 docker logs {container_name}")
    print(f"[+] 容器 {container_name} 已生效且运行正常。")


def build_router_ssh_cmd():
    ssh_key = os.getenv("ROUTER_SSH_KEY", "").strip()
    ssh_cmd = [
        "ssh",
        "-o", "BatchMode=yes",
        "-o", "ConnectTimeout=10",
        "-o", "StrictHostKeyChecking=accept-new",
    ]
    if ssh_key:
        ssh_cmd.extend(["-i", os.path.expanduser(ssh_key)])
        return ssh_cmd

    auth_sock = os.getenv("SSH_AUTH_SOCK", "").strip()
    if not auth_sock or not os.path.exists(auth_sock):
        raise RuntimeError(
            "未检测到可用的 SSH Agent (SSH_AUTH_SOCK)，且未配置 ROUTER_SSH_KEY。"
            "请开启 ForwardAgent / ssh -A 或在 .env 中设置 ROUTER_SSH_KEY 后再执行 --deploy。"
        )
    check = run_cmd(["ssh-add", "-l"], timeout=5)
    if check.returncode != 0:
        raise RuntimeError(
            f"SSH Agent 中未加载任何私钥，无法免密登录路由器:\n{(check.stderr or check.stdout).strip()}"
        )
    return ssh_cmd


def order_router_targets_backup_first(targets, ssh_cmd):
    """探测 VIP 归属，返回 [Backup..., Master...] 串行发布顺序，避免单次坏配置双杀。"""
    if len(targets) <= 1:
        return targets
    vip = os.getenv("ROUTER_VIP", "").strip()
    if not vip:
        print("[!] 提示: 多节点部署未设置 ROUTER_VIP，无法探测主备角色，按配置顺序串行部署。")
        return targets
    backups, masters = [], []
    probe = f"ip -4 addr show | grep -q 'inet {shlex.quote(vip)}/' && echo MASTER || echo BACKUP"
    for target in targets:
        res = run_cmd(ssh_cmd + [target, probe], timeout=10)
        if res.returncode != 0:
            raise RuntimeError(f"探测路由器角色失败 ({target}):\n{(res.stderr or res.stdout).strip()}")
        role = res.stdout.strip().splitlines()[-1] if res.stdout.strip() else "UNKNOWN"
        if role == "MASTER":
            masters.append(target)
        else:
            backups.append(target)
        print(f"[+] 节点角色探测: {target} -> {role} (VIP={vip})")
    ordered = backups + masters
    print(f"[+] 串行滚动发布顺序（先备后主）: {', '.join(ordered)}")
    return ordered


def deploy_to_routers(merged_template, custom_direct_content):
    targets = get_router_ssh_targets()
    if not targets:
        raise RuntimeError("未在 .env 或环境变量中配置 ROUTER_SSH_TARGETS 或 ROUTER_SSH_TARGET。")

    remote_path = os.getenv("ROUTER_CONFIG_PATH", "").strip() or DEFAULT_ROUTER_CONFIG_PATH
    remote_tmp = f"{remote_path}.new"
    remote_bak = f"{remote_path}.bak"
    remote_cd_path = os.getenv("ROUTER_CUSTOM_DIRECT_PATH", "").strip() or DEFAULT_ROUTER_CUSTOM_DIRECT_PATH
    remote_cd_dir = posixpath.dirname(remote_cd_path)
    remote_cd_tmp = f"{remote_cd_path}.new"

    ssh_cmd = build_router_ssh_cmd()
    ordered_targets = order_router_targets_backup_first(targets, ssh_cmd)

    sync_cd_script = (
        f"set -e; "
        f"mkdir -p {shlex.quote(remote_cd_dir)}; "
        f"cat > {shlex.quote(remote_cd_tmp)}; "
        f"mv {shlex.quote(remote_cd_tmp)} {shlex.quote(remote_cd_path)}"
    )

    remote_script = (
        f"set -e; "
        f"cat > {shlex.quote(remote_tmp)}; "
        f"sing-box check -c {shlex.quote(remote_tmp)}; "
        f"[ -f {shlex.quote(remote_path)} ] && cp {shlex.quote(remote_path)} {shlex.quote(remote_bak)}; "
        f"mv {shlex.quote(remote_tmp)} {shlex.quote(remote_path)}; "
        f"date +%s > /tmp/singbox-reloading; "
        f"/etc/init.d/sing-box restart; "
        f"sleep 3; "
        f"[ -x /usr/local/sbin/direct-bypass.sh ] && /usr/local/sbin/direct-bypass.sh || true; "
        f"rm -f /tmp/singbox-reloading; "
        f"pgrep -f '^/usr/bin/sing-box' >/dev/null 2>&1; "
        f"ip link show tun0 2>/dev/null | grep -q 'UP'"
    )

    for idx, ssh_target in enumerate(ordered_targets, start=1):
        node_cfg = copy.deepcopy(merged_template)
        normalize_api_service_listen(node_cfg, "router", ssh_target=ssh_target, verbose=True)
        node_content = json.dumps(node_cfg, ensure_ascii=False, indent=2) + "\n"

        print(f"\n[+] [{idx}/{len(ordered_targets)}] 同步自定义直连规则到 {ssh_target}:{remote_cd_path} ...")
        res_cd = run_cmd(ssh_cmd + [ssh_target, sync_cd_script], timeout=30, input_text=custom_direct_content)
        if res_cd.returncode != 0:
            raise RuntimeError(f"同步 custom_direct.json 到 {ssh_target} 失败（已中止后续节点）:\n{(res_cd.stderr or res_cd.stdout).strip()}")

        print(f"[+] [{idx}/{len(ordered_targets)}] 部署配置到 {ssh_target}:{remote_path} 并校验重启/存活...")
        res = run_cmd(ssh_cmd + [ssh_target, remote_script], timeout=60, input_text=node_content)
        if res.returncode != 0:
            raise RuntimeError(f"部署到路由器 {ssh_target} 失败（已中止后续节点）:\n{(res.stderr or res.stdout).strip()}")
        print(f"[+] [{idx}/{len(ordered_targets)}] 路由器 {ssh_target} 已校验、替换、重启并通过存活检查。")


def process_profile(name, spec, sub_data, custom_direct_content, custom_direct_data, args):
    print(f"\n=== [{name}] 开始处理 ===")
    container_name = os.getenv("CONTAINER_NAME", "").strip() or DEFAULT_CONTAINER_NAME
    template_src = args.template or get_default_template()
    target_path = os.path.abspath(args.output or spec["output"])
    reload_mode = args.reload or spec["reload_mode"]
    container_dir = spec["container_dir"]

    if args.tun:
        inbound_mode = "tun"
    elif args.mixed:
        inbound_mode = "mixed"
    else:
        inbound_mode = spec["inbound_mode"]

    cd_mode = args.custom_direct_mode or spec["custom_direct_mode"]

    staging_name = f".singbox_check_{name}.tmp"
    staging_path = os.path.join(BASE_DIR, staging_name)
    target_tmp_path = f"{target_path}.tmp"
    container_staging_path = posixpath.join(container_dir, staging_name) if container_dir else ""

    try:
        print(f"[+] 正在加载配置模板: {template_src}")
        merged = build_config(
            load_json(template_src),
            sub_data,
            name,
            inbound_mode,
            cd_mode,
            custom_direct_data,
            container_dir,
        )
        new_content = json.dumps(merged, ensure_ascii=False, indent=2) + "\n"

        unchanged = False
        if not args.force and not args.dry_run and os.path.exists(target_path):
            with open(target_path, "r", encoding="utf-8") as f:
                unchanged = f.read() == new_content

        if unchanged:
            print(f"[+] 生成的配置与 {target_path} 完全一致，跳过本地写入与容器重载。")
            if name == "router" and args.deploy:
                deploy_to_routers(merged, custom_direct_content)
            return

        with open(staging_path, "w", encoding="utf-8") as f:
            f.write(new_content)
        os.chmod(staging_path, 0o644)

        validate_config(staging_path, container_staging_path, container_name, cd_mode, args.skip_check)

        if args.dry_run:
            print(f"[+] --dry-run：校验通过，未写入 {target_path}。")
            return

        os.makedirs(os.path.dirname(target_path), exist_ok=True)
        if os.path.exists(target_path):
            shutil.copy2(target_path, f"{target_path}.bak")

        with open(target_tmp_path, "w", encoding="utf-8") as f:
            f.write(new_content)
        os.chmod(target_tmp_path, 0o644)
        os.replace(target_tmp_path, target_path)
        print(f"[+] 已生成配置文件: {target_path}")

        reload_container(reload_mode, container_name)

        if name == "router" and args.deploy:
            deploy_to_routers(merged, custom_direct_content)
    finally:
        for tmp in (staging_path, target_tmp_path):
            if os.path.exists(tmp):
                try:
                    os.remove(tmp)
                except OSError:
                    pass


def main():
    args = parse_args()
    if args.profile == "all" and (args.template or args.output):
        print("[-] 错误: 使用 all 模式时不能同时指定 --template 或 --output。", file=sys.stderr)
        sys.exit(1)

    load_dotenv(os.path.join(BASE_DIR, ".env"))
    sub_url = os.getenv("SUB_URL", "").strip()
    if not sub_url:
        print("[-] 错误: 未在 .env 或环境变量中配置 SUB_URL。", file=sys.stderr)
        sys.exit(1)

    all_profiles = get_profiles()
    profile_names = ["mixed", "router"] if args.profile == "all" else [args.profile]
    try:
        custom_direct_content, custom_direct_data = ensure_custom_direct_file()
        print("[+] 正在拉取节点订阅数据...")
        sub_data = load_json(sub_url)
        for name in profile_names:
            process_profile(name, all_profiles[name], sub_data, custom_direct_content, custom_direct_data, args)
    except Exception as e:
        print(f"[-] 执行失败: {e}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
