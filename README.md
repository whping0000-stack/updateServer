# 通用多项目软件更新服务端

基于 Python + Flask 的通用软件更新服务端，支持多个项目、多版本管理、当前版本指针（可回退）、
安装包下载（支持 HTTP Range 断点续传）以及客户端更新查询接口。所有管理界面均为中文。

## 功能概览

- 多项目管理：一个服务托管多个软件项目，各自独立版本线。
- 版本管理：上传新版本、设为当前版本、删除版本、删除项目。
- 更新查询：`GET /api/check?project=<key>&version=<客户端版本>`。
- 安装包下载：`GET /download/<project>/<filename>`，支持断点续传（HTTP Range）。
- 健康检查：`GET /api/health`。
- 管理接口鉴权：令牌来自环境变量 `WHP_ADMIN_PASSWORD`。

## 接口一览

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/` | 首页：项目列表 + 创建项目表单 |
| GET | `/project/<key>` | 项目管理页 |
| POST | `/admin/project/create` | 创建项目（name、key 可选、token） |
| POST | `/admin/project/delete` | 删除项目（key、token） |
| POST | `/admin/upload` | 上传新版本（project、version、notes、set_current 可选、token、file） |
| POST | `/admin/set-current` | 设为当前版本 / 回退（project、version、token） |
| POST | `/admin/delete-version` | 删除版本（project、version、token） |
| GET | `/api/check` | 查询更新（project、version） |
| GET | `/download/<project>/<filename>` | 下载安装包（支持 Range） |
| GET | `/api/health` | 健康检查 |

## 环境变量

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `WHP_UPDATE_HOST` | `0.0.0.0` | 监听地址 |
| `WHP_UPDATE_PORT` | `8080` | 监听端口 |
| `WHP_ADMIN_PASSWORD` | （无，必须设置） | 管理员令牌，只通过环境变量注入，不写入项目文件 |
| `WHP_DATA_DIR` | `./data` | 数据目录（元数据与安装包） |
| `WHP_PUBLIC_BASE_URL` | 空 | 对外下载基地址，留空则按请求自动推断 |

## 数据存放

```
updateServer/
└── data/
    ├── versions.json                 # 项目与版本元数据
    └── files/<project>/<filename>    # 各项目的安装包
```

---

## 一、本机开发运行

Windows / macOS / Linux 通用：

```bash
cd updateServer
pip install -r requirements.txt
python app.py
```

启动后访问：<http://127.0.0.1:8080>

开发时可临时指定端口与令牌（PowerShell 示例）：

```powershell
$env:WHP_UPDATE_PORT = "8081"
$env:WHP_ADMIN_PASSWORD = "mysecret"
python app.py
```

Linux/macOS：

```bash
WHP_UPDATE_PORT=8081 WHP_ADMIN_PASSWORD=mysecret python app.py
```

## 二、Linux 服务器部署

目标目录示例：`/home/ubuntu/whp/updateServer`，默认端口 `8080`。

### 1. 上传代码

将 `updateServer` 整个目录上传到服务器，例如：

```bash
scp -r updateServer ubuntu@<服务器IP>:/home/ubuntu/whp/
```

### 2. 创建虚拟环境并安装依赖

```bash
cd /home/ubuntu/whp/updateServer
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
```

### 3. 启动方式（二选一）

#### 方式 A：nohup 后台运行

```bash
cd /home/ubuntu/whp/updateServer
export WHP_ADMIN_PASSWORD=你的强口令
export WHP_UPDATE_PORT=8080
nohup ./venv/bin/python app.py > update.log 2>&1 &
```

查看日志与停止：

```bash
tail -f update.log
pkill -f "updateServer/app.py"
```

#### 方式 B：systemd 开机自启（推荐）

项目内已提供示例单元文件 `whp-update.service`，按需修改其中的路径与端口。
**管理员令牌不写在单元文件里**，而是放在项目外的环境文件 `/etc/whp-update.env`（权限 600）：

```bash
sudo tee /etc/whp-update.env > /dev/null <<'EOF'
WHP_ADMIN_PASSWORD=你的强口令
EOF
sudo chmod 600 /etc/whp-update.env
```

```ini
[Unit]
Description=WHP 通用软件更新服务端
After=network.target

[Service]
Type=simple
User=ubuntu
WorkingDirectory=/home/ubuntu/whp/updateServer
ExecStart=/home/ubuntu/whp/updateServer/venv/bin/python /home/ubuntu/whp/updateServer/app.py
Environment=WHP_UPDATE_PORT=8080
EnvironmentFile=/etc/whp-update.env
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
```

安装并启用：

```bash
sudo cp whp-update.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable whp-update
sudo systemctl start whp-update
sudo systemctl status whp-update
```

### 4. 放行端口与防火墙 / 安全组

服务默认监听 `8080`，需要放行该端口才能被外部访问。

- 云服务器安全组：在控制台的安全组入方向规则中放行 `TCP 8080`（可限制来源 IP）。
- Linux 本机防火墙（若启用 ufw / firewalld）：

```bash
# ufw
sudo ufw allow 8080/tcp

# firewalld
sudo firewall-cmd --permanent --add-port=8080/tcp
sudo firewall-cmd --reload
```

验证：

```bash
curl http://127.0.0.1:8080/api/health
```

## 三、使用流程

1. 打开首页 `http://<服务器IP>:8080/`。
2. 在「创建项目」中填写项目名称、可选 key、管理令牌，提交创建。
3. 进入项目管理页，复制「版本检测地址」给客户端使用；通过「上传新版本」上传安装包。
4. 客户端按 `GET /api/check?project=<key>&version=<当前版本>` 查询是否有更新，
   若返回 `latest: true` 则按 `download_url` 下载安装包。
5. 需要回退时，在版本列表中点击目标版本的「设为当前版本」。

## 四、客户端更新查询返回示例

有更新：

```json
{
  "latest": true,
  "project": "whpweb-electron",
  "current_version": "1.7.9",
  "version": "1.7.10",
  "notes": "修复若干问题",
  "filename": "whpweb-setup-1.7.10.exe",
  "download_url": "http://<host>:<port>/download/whpweb-electron/whpweb-setup-1.7.10.exe",
  "size": 123456789,
  "sha256": "……",
  "uploaded_at": "2026-12-22 10:00:00"
}
```

无更新：

```json
{ "latest": false, "project": "whpweb-electron", "current_version": "1.7.10" }
```

项目不存在：

```json
{ "latest": false, "message": "项目不存在" }
```
