# -*- coding: utf-8 -*-
"""
通用多项目软件更新服务端。

基于 Flask，提供：
  - 项目与版本管理页面（中文界面）
  - 版本查询接口 /api/check
  - 安装包下载（支持 HTTP Range 断点续传）
  - 健康检查 /api/health

数据保存在 data/versions.json，安装包保存在 data/files/<project>/<filename>。
所有对元数据文件的读写均加锁，避免并发写坏文件。
"""

import hashlib
import json
import os
import re
import shutil
import threading
import urllib.parse
from datetime import datetime

from flask import (
    Flask,
    Response,
    jsonify,
    redirect,
    render_template,
    request,
    url_for,
    send_file,
)

import config

app = Flask(__name__)

# 全局锁：保护 versions.json 的读改写
LOCK = threading.RLock()

# 客户端可携带令牌的 Cookie 名称
TOKEN_COOKIE = "whp_token"


# ---------------------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------------------

def now_str():
    """当前时间字符串，格式：2026-12-22 10:00:00。"""
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def load_data():
    """读取版本元数据，文件不存在或损坏时返回空结构。"""
    if not os.path.isfile(config.VERSIONS_FILE):
        return {"projects": {}}
    try:
        with open(config.VERSIONS_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict) or "projects" not in data:
            return {"projects": {}}
        return data
    except (ValueError, OSError):
        # 文件损坏时不覆盖，仅返回空结构（避免丢数据）
        return {"projects": {}}


def save_data(data):
    """原子写回版本元数据（先写临时文件再替换）。"""
    config.ensure_dirs()
    tmp = config.VERSIONS_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, config.VERSIONS_FILE)


def slugify(name):
    """根据项目名称生成 key：转小写、空格转 -、去除非 [a-z0-9-] 字符。"""
    s = (name or "").strip().lower().replace(" ", "-")
    s = re.sub(r"[^a-z0-9-]", "", s)
    s = re.sub(r"-{2,}", "-", s).strip("-")
    return s or "project"


def sha256_file(path):
    """分块计算文件 sha256。"""
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def format_size(num):
    """把字节数格式化为易读字符串。"""
    try:
        num = float(num)
    except (TypeError, ValueError):
        return "0 B"
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if num < 1024 or unit == "TB":
            return ("%d %s" % (num, unit)) if unit == "B" else ("%.2f %s" % (num, unit))
        num /= 1024


def get_base_url():
    """对外访问基地址：优先环境变量，否则按当前请求推断。"""
    if config.PUBLIC_BASE_URL:
        return config.PUBLIC_BASE_URL
    return request.host_url.rstrip("/")


def build_download_url(project_key, filename):
    """构造安装包的绝对下载地址。"""
    return "%s/download/%s/%s" % (
        get_base_url(),
        urllib.parse.quote(project_key),
        urllib.parse.quote(filename),
    )


# ---------------------------------------------------------------------------
# 管理员鉴权
# ---------------------------------------------------------------------------

def _extract_token():
    """按优先级提取令牌：表单字段 -> HTTP Basic Auth -> Cookie。"""
    token = request.values.get("token")
    if token:
        return token

    auth = request.authorization
    if auth:
        if auth.password:
            return auth.password
        if auth.username:
            return auth.username

    token = request.cookies.get(TOKEN_COOKIE)
    if token:
        return token

    return None


def _error_page(message, code=403):
    """返回中文错误页面。"""
    html = (
        "<!DOCTYPE html><html lang=\"zh-CN\"><head><meta charset=\"utf-8\">"
        "<title>访问被拒绝</title>"
        "<style>body{font-family:Arial,'Microsoft YaHei',sans-serif;margin:60px;color:#333}"
        "h2{color:#c0392b}</style></head><body>"
        "<h2>访问被拒绝</h2><p>%s</p>"
        "<p><a href=\"javascript:history.back()\">返回上一页</a></p>"
        "</body></html>" % message
    )
    return Response(html, status=code, mimetype="text/html")


def _require_admin():
    """校验管理员令牌；通过返回 None，否则返回错误响应（401/403）。"""
    token = _extract_token()
    if token is None:
        return _error_page("缺少管理令牌，无权访问管理接口。", 401)
    if token != config.ADMIN_PASSWORD:
        return _error_page("管理令牌错误，无权访问管理接口。", 403)
    return None


def _remember_token(resp):
    """操作成功后写入令牌 Cookie，便于后续请求免重复输入。"""
    resp.set_cookie(TOKEN_COOKIE, config.ADMIN_PASSWORD, samesite="Lax")
    return resp


def _find_version(proj, version):
    """在项目的版本列表中查找指定版本记录。"""
    for v in proj.get("versions", []):
        if v.get("version") == version:
            return v
    return None


# 模板可用工具函数
app.jinja_env.globals["build_download_url"] = build_download_url
app.jinja_env.filters["format_size"] = format_size


# ---------------------------------------------------------------------------
# 页面路由
# ---------------------------------------------------------------------------

@app.route("/")
def index():
    """首页：项目列表 + 创建项目表单。"""
    with LOCK:
        data = load_data()
    projects = list(data["projects"].values())
    return render_template("index.html", projects=projects)


@app.route("/project/<key>")
def project_page(key):
    """项目管理页：版本列表、上传表单、设为当前版本、删除版本。"""
    with LOCK:
        data = load_data()
    proj = data["projects"].get(key)
    if proj is None:
        return _error_page("项目不存在。", 404)

    base = get_base_url()
    # 检测地址含 version 参数，实际使用时由客户端替换为自己的当前版本号
    check_version = proj.get("current") or "1.7.10"
    check_url = "%s/api/check?project=%s&version=%s" % (
        base,
        urllib.parse.quote(key),
        urllib.parse.quote(check_version),
    )
    download_base = "%s/download/%s/" % (base, urllib.parse.quote(key))
    return render_template(
        "project.html",
        project=proj,
        check_url=check_url,
        download_base=download_base,
    )


# ---------------------------------------------------------------------------
# 管理接口
# ---------------------------------------------------------------------------

@app.route("/admin/project/create", methods=["POST"])
def admin_project_create():
    """创建项目。"""
    err = _require_admin()
    if err:
        return err

    name = (request.form.get("name") or "").strip()
    key = (request.form.get("key") or "").strip()
    if not name:
        return _error_page("项目名称不能为空。", 400)

    if not key:
        key = slugify(name)
    if not re.match(r"^[A-Za-z0-9-]+$", key):
        return _error_page("项目 key 只能包含字母、数字和连字符。", 400)

    with LOCK:
        data = load_data()
        if key in data["projects"]:
            return _error_page("项目 key 已存在。", 400)
        data["projects"][key] = {
            "key": key,
            "name": name,
            "created_at": now_str(),
            "current": "",
            "versions": [],
        }
        save_data(data)

    os.makedirs(os.path.join(config.FILES_DIR, key), exist_ok=True)
    return _remember_token(redirect(url_for("project_page", key=key)))


@app.route("/admin/project/delete", methods=["POST"])
def admin_project_delete():
    """删除项目及其全部文件。"""
    err = _require_admin()
    if err:
        return err

    key = (request.form.get("key") or "").strip()
    with LOCK:
        data = load_data()
        if key not in data["projects"]:
            return _error_page("项目不存在。", 404)
        del data["projects"][key]
        save_data(data)

    shutil.rmtree(os.path.join(config.FILES_DIR, key), ignore_errors=True)
    return _remember_token(redirect(url_for("index")))


@app.route("/admin/upload", methods=["POST"])
def admin_upload():
    """上传新版本。"""
    err = _require_admin()
    if err:
        return err

    project = (request.form.get("project") or "").strip()
    version = (request.form.get("version") or "").strip()
    notes = (request.form.get("notes") or "").strip()
    set_current = request.form.get("set_current") in ("1", "true", "on", "yes")
    uploaded = request.files.get("file")

    if not project:
        return _error_page("请指定项目。", 400)
    if not version:
        return _error_page("版本号不能为空。", 400)
    if uploaded is None or not uploaded.filename:
        return _error_page("请选择要上传的安装包文件。", 400)

    # 保留原文件名（可能含中文），仅去掉路径部分，防止目录穿越
    filename = os.path.basename(uploaded.filename.replace("\\", "/")).strip()
    if not filename:
        return _error_page("文件名无效。", 400)

    with LOCK:
        data = load_data()
        proj = data["projects"].get(project)
        if proj is None:
            return _error_page("项目不存在。", 404)

        # 存储文件名加版本前缀，避免不同版本使用相同文件名时互相覆盖
        safe_version = re.sub(r"[^A-Za-z0-9._-]", "_", version) or "version"
        stored_name = "%s__%s" % (safe_version, filename)

        proj_dir = os.path.join(config.FILES_DIR, project)
        os.makedirs(proj_dir, exist_ok=True)
        dest = os.path.join(proj_dir, stored_name)
        uploaded.save(dest)

        entry = {
            "version": version,
            "notes": notes,
            "filename": stored_name,
            "size": os.path.getsize(dest),
            "sha256": sha256_file(dest),
            "uploaded_at": now_str(),
        }

        # 同版本号已存在时先移除旧记录，再插入到列表最前
        proj["versions"] = [v for v in proj["versions"] if v.get("version") != version]
        proj["versions"].insert(0, entry)

        if set_current:
            proj["current"] = version

        save_data(data)

    return _remember_token(redirect(url_for("project_page", key=project)))


@app.route("/admin/set-current", methods=["POST"])
def admin_set_current():
    """设为当前版本 / 回退到指定版本。"""
    err = _require_admin()
    if err:
        return err

    project = (request.form.get("project") or "").strip()
    version = (request.form.get("version") or "").strip()

    with LOCK:
        data = load_data()
        proj = data["projects"].get(project)
        if proj is None:
            return _error_page("项目不存在。", 404)
        if _find_version(proj, version) is None:
            return _error_page("版本不存在。", 404)
        proj["current"] = version
        save_data(data)

    return _remember_token(redirect(url_for("project_page", key=project)))


@app.route("/admin/delete-version", methods=["POST"])
def admin_delete_version():
    """删除指定版本及其安装包文件。"""
    err = _require_admin()
    if err:
        return err

    project = (request.form.get("project") or "").strip()
    version = (request.form.get("version") or "").strip()

    with LOCK:
        data = load_data()
        proj = data["projects"].get(project)
        if proj is None:
            return _error_page("项目不存在。", 404)

        target = _find_version(proj, version)
        if target is None:
            return _error_page("版本不存在。", 404)

        proj["versions"] = [v for v in proj["versions"] if v.get("version") != version]

        # 删除对应文件
        file_path = os.path.join(config.FILES_DIR, project, target.get("filename", ""))
        try:
            if os.path.isfile(file_path):
                os.remove(file_path)
        except OSError:
            pass

        # 若删除的是当前版本，自动回落到列表第一个（最近）版本
        if proj.get("current") == version:
            proj["current"] = proj["versions"][0]["version"] if proj["versions"] else ""

        save_data(data)

    return _remember_token(redirect(url_for("project_page", key=project)))


# ---------------------------------------------------------------------------
# 对外接口
# ---------------------------------------------------------------------------

@app.route("/api/check")
def api_check():
    """查询更新。"""
    project = request.args.get("project", "")
    version = request.args.get("version", "")

    with LOCK:
        data = load_data()

    proj = data["projects"].get(project)
    if proj is None:
        return jsonify({"latest": False, "message": "项目不存在"})

    current = proj.get("current") or ""
    result = {
        "latest": False,
        "project": project,
        "current_version": version,
    }

    # 当前版本指针与客户端版本不一致时，返回可更新信息
    if current and current != version:
        info = _find_version(proj, current)
        if info is not None:
            result.update({
                "latest": True,
                "version": current,
                "notes": info.get("notes", ""),
                "filename": info.get("filename", ""),
                "download_url": build_download_url(project, info.get("filename", "")),
                "size": info.get("size", 0),
                "sha256": info.get("sha256", ""),
                "uploaded_at": info.get("uploaded_at", ""),
            })
            return jsonify(result)

    return jsonify(result)


@app.route("/download/<project>/<path:filename>")
def download(project, filename):
    """下载安装包，支持 HTTP Range 断点续传。"""
    project_dir = os.path.join(config.FILES_DIR, project)
    file_path = os.path.join(project_dir, filename)

    # 防止路径穿越
    abs_dir = os.path.abspath(project_dir)
    abs_file = os.path.abspath(file_path)
    if not (abs_file == abs_dir or abs_file.startswith(abs_dir + os.sep)):
        return _error_page("无效的文件路径。", 400)
    if not os.path.isfile(file_path):
        return _error_page("文件不存在。", 404)

    file_size = os.path.getsize(file_path)

    # 文件名可能含中文，兼容简单 ascii 名与 RFC 5987 编码名
    fallback_name = re.sub(r"[^A-Za-z0-9._-]", "_", filename) or "download"
    disposition = "attachment; filename=\"%s\"; filename*=UTF-8''%s" % (
        fallback_name,
        urllib.parse.quote(filename),
    )

    range_header = request.headers.get("Range")
    m = re.match(r"bytes=(\d*)-(\d*)", range_header) if range_header else None

    def stream(start, length):
        with open(file_path, "rb") as f:
            f.seek(start)
            remaining = length
            while remaining > 0:
                chunk = f.read(min(1024 * 1024, remaining))
                if not chunk:
                    break
                remaining -= len(chunk)
                yield chunk

    if m:
        start_s, end_s = m.group(1), m.group(2)
        if start_s == "":
            # 后缀范围：bytes=-N
            length = int(end_s) if end_s else 0
            start = max(0, file_size - length)
            end = file_size - 1
        else:
            start = int(start_s)
            end = int(end_s) if end_s else file_size - 1

        start = max(0, start)
        end = min(end, file_size - 1)

        if start > end or file_size == 0:
            return Response(
                status=416,
                headers={"Content-Range": "bytes */%d" % file_size},
            )

        length = end - start + 1
        resp = Response(stream(start, length), status=206, mimetype="application/octet-stream")
        resp.headers["Content-Length"] = str(length)
        resp.headers["Content-Range"] = "bytes %d-%d/%d" % (start, end, file_size)
        resp.headers["Accept-Ranges"] = "bytes"
        resp.headers["Content-Disposition"] = disposition
        return resp

    # 无 Range：返回完整文件
    resp = send_file(
        file_path,
        as_attachment=True,
        download_name=filename,
        conditional=True,
    )
    resp.headers["Accept-Ranges"] = "bytes"
    resp.headers["Content-Disposition"] = disposition
    return resp


@app.route("/api/health")
def api_health():
    """健康检查。"""
    with LOCK:
        data = load_data()
    return jsonify({"status": "ok", "projects": list(data["projects"].keys())})


if __name__ == "__main__":
    # 启动前确保数据目录存在、必要配置已注入
    config.ensure_dirs()
    config.validate()
    app.run(host=config.HOST, port=config.PORT)
