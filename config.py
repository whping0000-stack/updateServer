# -*- coding: utf-8 -*-
"""
通用多项目软件更新服务端 —— 集中配置。

所有配置项均可通过环境变量覆盖，便于在 Linux 服务器上部署时灵活调整。
"""

import os

# 本文件所在目录（updateServer/）
BASE_DIR = os.path.dirname(os.path.abspath(__file__))

# 监听地址，默认 0.0.0.0（允许外部访问）
HOST = os.environ.get("WHP_UPDATE_HOST", "0.0.0.0")

# 监听端口，默认 8080
PORT = int(os.environ.get("WHP_UPDATE_PORT", "8080"))

# 管理员令牌：不在此处写死，必须通过环境变量 WHP_ADMIN_PASSWORD 注入（放在项目外）
ADMIN_PASSWORD = os.environ.get("WHP_ADMIN_PASSWORD", "").strip()

# 数据目录，默认本文件同级的 data 目录
DATA_DIR = os.environ.get("WHP_DATA_DIR", os.path.join(BASE_DIR, "data"))

# 版本元数据文件
VERSIONS_FILE = os.path.join(DATA_DIR, "versions.json")

# 安装包存放目录
FILES_DIR = os.path.join(DATA_DIR, "files")

# 对外公共访问基地址（如 https://update.example.com），为空则根据请求自动推断
PUBLIC_BASE_URL = os.environ.get("WHP_PUBLIC_BASE_URL", "").rstrip("/")


def ensure_dirs():
    """确保数据目录存在。"""
    os.makedirs(DATA_DIR, exist_ok=True)
    os.makedirs(FILES_DIR, exist_ok=True)


def validate():
    """启动前校验必要配置，缺失时直接报错退出，避免服务静默无法管理。"""
    if not ADMIN_PASSWORD:
        raise RuntimeError(
            "未设置管理员令牌。请通过环境变量 WHP_ADMIN_PASSWORD 注入，"
            "例如：export WHP_ADMIN_PASSWORD=你的强口令"
        )
