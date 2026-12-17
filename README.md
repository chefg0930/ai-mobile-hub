# AI Mobile Hub

手机端（iPhone PWA）与 PC 端双栏同步的本地 AI Agent 远程中控台。支持在手机与电脑上统一管理 **WorkBuddy** 与 **Antigravity**（并预留插件化适配层，可扩展 **Codex / Claude Code / Gemini CLI / OpenCode** 等 Harness），实现实时额度对比、智能选型推荐、项目/分组树管理、每任务模型切换、PC 端会话双向同步、Bark 推送以及流式 Edge-TTS 语音播报。

## 核心特性

- **手机 PWA × PC 双栏同步**：手机端单栏操作流畅，PC 宽屏（≥ 960px）自动左右分栏实时同步（3 秒无感刷新）。
- **双引擎实时额度对比与推荐**：
  - **Antigravity**：直接通过 `agy usage --json` 读取 5 小时池 / 周池实时配额与模型分布；
  - **WorkBuddy**：支持基线校准 + 本地 SQLite/CLI JSONL 精确扣减 + 电脑空闲 5 分钟且未锁屏时自动 UIA 识别桌面积分；
  - 使用轻量模型结合双方实时额度智能推荐更适合的任务执行引擎。
- **1:1 桌面项目与分组树 + 历史续聊**：还原桌面端项目/分组与近期任务树形列表，可查看正在运行任务的实时状态、模型反馈与上下文空间占用，并在任意历史任务上直接续聊。
- **每任务独立模型选择**：在派发新任务、推荐确认弹窗与详情追问栏均支持独立切换并持久化 `--model`。
- **PC 端全链路同步与一键续聊**：
  - 手机端对话自动原生写回 WorkBuddy 桌面端记录与本地 SQLite；
  - 同步生成中央与目标工作区下的 `.ai-mobile-hub-sync/*.md` 交接档案；
  - 支持在桌面一键弹出终端 `agy --resume` / `codebuddy --resume` 或一键复制交接上下文。
- **流式语音播报（Edge-TTS）**：内置毫秒级本地口语摘要 + Edge-TTS 边合成边播放 + 任务完成后台预合成缓存，命中缓存毫秒级秒开。
- **公网中转 + 局域网自动直连**：内置纯 Python 标准库反向 TCP 中转隧道（零第三方二进制），外出走云主机中转，回家连上 Wi-Fi 后 0.9 秒内自动切回局域网直连。

---

## 快速开始（Windows）

### 1. 环境准备
- Python `3.11+`
- 已安装并登录需要控制的本地 AI CLI：
  - **Antigravity CLI**（`agy.exe`）
  - **WorkBuddy / CodeBuddy CLI**（可全局安装或在 `runtime/node/` 放置 `codebuddy.cmd`）

### 2. 安装依赖与启动

```powershell
# 1. 创建虚拟环境并安装依赖
python -m venv .venv
.\.venv\Scripts\pip install -r requirements.txt
# 国内网络可使用清华镜像加速：
# .\.venv\Scripts\pip install -i https://pypi.tuna.tsinghua.edu.cn/simple -r requirements.txt

# 2. 启动主服务（首次运行会自动生成 data\config.json 与随机 6 位访问口令）
.\.venv\Scripts\python -m uvicorn server:app --host 0.0.0.0 --port 8787
```

首次启动后查看 `data\config.json` 中的 `"pin"` 字段即为初始访问口令；用电脑或同一局域网下的手机浏览器打开 `http://<你的电脑局域网IP>:8787` 即可使用。

> 也可运行根目录的 `start.bat` 快速启动、`open_pc_app.bat` 以桌面应用窗口打开，或双击 `install_autostart.bat` 注册开机自启（无需管理员权限）。

---

## 远程公网互联配置（3 种方式任选）

本仓库不包含任何服务器 IP 或中转密钥，请根据自身条件任选一种公网访问方式：

### 方式一：自有云主机纯 Python 反向中转（推荐，手机免开 VPN）

本项目自带零依赖反向 TCP 隧道（[services/tunnel_client.py](services/tunnel_client.py) + [deploy/install_relay_server.sh.example](deploy/install_relay_server.sh.example)），不需要在电脑端额外下载二进制程序：

1. **云主机安全组放行端口**：在你的云主机控制台入方向放行两个 TCP 端口（默认 `7000` 用于隧道控制、`18787` 用于手机公网访问）。
2. **在云主机安装并启动中转服务**（Linux + `python3`）：

   ```bash
   # 将环境变量替换为你的真实服务器 IP 与自定义密钥（不填 RELAY_TOKEN 则会自动随机生成）
   cp deploy/install_relay_server.sh.example deploy/install_relay_server.sh
   chmod +x deploy/install_relay_server.sh
   SERVER_IP=<YOUR_SERVER_IP> RELAY_TOKEN=<YOUR_32_HEX_TOKEN> sudo bash deploy/install_relay_server.sh
   ```

3. **配置本地 `data/config.json`**（可参考 `config.example.json`）：

   ```json
   {
     "lan_url": "http://<你的电脑局域网IP>:8787",
     "public_url": "http://<YOUR_SERVER_IP>:18787",
     "base_url": "http://<YOUR_SERVER_IP>:18787",
     "auto_switch_lan": true,
     "tunnel": {
       "server_host": "<YOUR_SERVER_IP>",
       "control_port": 7000,
       "remote_port": 18787,
       "token": "<与云主机一致的 RELAY_TOKEN>",
       "enabled": true
     }
   }
   ```

4. **启动本地隧道客户端**（运行 `install_autostart.bat` 后会随开机自动拉起）：

   ```powershell
   .\.venv\Scripts\python services\tunnel_client.py
   ```

   之后手机固定收藏 `http://<YOUR_SERVER_IP>:18787`：外出走云主机中转，回家连上 Wi-Fi 后页面会自动探测 `lan_url` 并在 0.9 秒内切回局域网直连。

### 方式二：EasyTier / Tailscale / ZeroTier 虚拟组网（零公网端口暴露）
- 在本地电脑与手机上登录同一个组网账户（云主机可作为中转节点）。
- 手机直接访问电脑分配到的虚拟内网 IP（如 `http://10.x.x.x:8787`），在家自动直连、出门自动中转。

### 方式三：FRP / Cloudflare Tunnel / Nginx HTTPS 反代
- 将本地 `127.0.0.1:8787` 映射到你的域名并启用 HTTPS（推荐生产环境配合自定义域名 + HTTPS 使用，同时在网页右上角 **⚙ 设置** 修改更长的访问口令）。

---

## 扩展其他 Harness（Codex / Claude Code / Gemini CLI / OpenCode）

项目已抽出统一插件接口层，位于 `adapters/`：

- [adapters/base.py](adapters/base.py)：定义标准 `HarnessAdapter` 协议，包含 6 项核心能力：
  1. `run_turn` / `resume_command`（非交互执行与终端 `--resume`）
  2. `get_session_detail`（会话消息与上下文占用解析）
  3. `list_projects` / `get_sidebar_tree`（项目与分组树同步）
  4. `list_models`（模型目录读取与透传）
  5. `list_running_tasks`（实时任务监控）
  6. `get_quota`（额度或本地 token 用量统计）
- [adapters/registry.py](adapters/registry.py)：集中注册已启用的引擎适配器（可通过 `GET /api/harnesses` 查看）。
- [adapters/example_adapter.py](adapters/example_adapter.py)：提供可直接复制改造的新 Harness 接入模板（例如接入 `~/.codex` 或 `~/.claude/projects`）。

---

## 安全建议

- 请勿将 `data/config.json`、`data/hub.db`、`deploy/install_relay_server.sh` 上传到公开仓库（`.gitignore` 已默认屏蔽）。
- 暴露到公网后，请第一时间修改默认 6 位口令为更长密码，并尽量配合反向代理 HTTPS 使用。

## License

[MIT License](LICENSE)
