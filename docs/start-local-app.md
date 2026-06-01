# 本地页面启动说明

这个文档用于以后快速打开本地页面：

<http://127.0.0.1:8501/>

## 最常用方法

1. 按 `Command + 空格`。
2. 输入 `Terminal` 或 `终端`，然后按回车。
3. 在 Terminal 里复制执行下面三行：

```bash
cd /Users/gengshuoyang/Desktop/GX
.venv/bin/python scripts/dev_app.py start
open http://127.0.0.1:8501/
```

这三行已经实际验证可用。正常情况下，页面会自动在浏览器打开。

## 1. 进入项目目录

打开 macOS 的 Terminal，然后执行：

```bash
cd /Users/gengshuoyang/Desktop/GX
```

## 2. 检查页面是否已经运行

```bash
.venv/bin/python scripts/dev_app.py status
```

如果看到：

```text
已运行：http://127.0.0.1:8501
```

说明服务已经启动，直接打开：

<http://127.0.0.1:8501/>

如果看到：

```text
未运行：http://127.0.0.1:8501
```

继续执行下一步启动。

## 3. 启动页面

```bash
.venv/bin/python scripts/dev_app.py start
```

看到类似下面内容就是启动成功：

```text
You can now view your Streamlit app in your browser.
URL: http://127.0.0.1:8501
```

然后打开：

<http://127.0.0.1:8501/>

## 4. 停止页面

在启动页面的那个 Terminal 窗口里按：

```text
Ctrl+C
```

按完以后，页面服务就会停止。

## 5. 重启页面

如果页面打不开、卡住、或者想重新加载服务，执行：

```bash
.venv/bin/python scripts/dev_app.py restart
```

## 6. 常见问题

### 端口是否被占用

```bash
lsof -nP -iTCP:8501 -sTCP:LISTEN
```

如果有输出，说明 8501 端口上有进程在运行。

### 依赖缺失或找不到 Streamlit

如果提示找不到 Streamlit，执行：

```bash
.venv/bin/pip install -r requirements.txt
```

然后再启动：

```bash
.venv/bin/python scripts/dev_app.py start
```

### 在 Codex 里启动失败

如果在 Codex 沙箱环境里启动，可能会看到：

```text
PermissionError: [Errno 1] Operation not permitted
```

这通常是沙箱不允许监听本地端口。最简单的做法是打开 macOS 自带 Terminal，在 Terminal 里执行本文档里的启动命令。

## 7. 最短命令版

日常只需要记这三行：

```bash
cd /Users/gengshuoyang/Desktop/GX
.venv/bin/python scripts/dev_app.py start
open http://127.0.0.1:8501/
```
