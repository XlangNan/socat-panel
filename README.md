# socat-panel

带登录的 socat 端口转发 Web 管理面板。单文件、零 Python 依赖。

- 网页里增删改、启停 TCP 转发，支持端口段批量添加
- 每条规则可单独设置 **开机自启**
- 面板本身以 systemd 服务运行，随系统开机启动

## 一键安装

```bash
bash <(curl -fsSL https://raw.githubusercontent.com/YOUR_GITHUB_USER/socat-panel/main/install.sh)
```

安装结束会打印面板地址、账号和随机密码（仅显示一次）。

可选环境变量：

```bash
PANEL_PORT=9000 PANEL_HOST=127.0.0.1 PANEL_USER=me bash <(curl -fsSL .../install.sh)
```

| 变量 | 默认 | 说明 |
|---|---|---|
| `PANEL_PORT` | 8080 | 面板端口 |
| `PANEL_HOST` | 0.0.0.0 | 面板监听地址，填 127.0.0.1 则只允许本机访问 |
| `PANEL_USER` | admin | 初始账号 |
| `PANEL_PASS` | 随机 | 初始密码 |

升级：重新执行同一条命令（保留账号和规则）。

```bash
bash <(curl -fsSL .../install.sh) reset-password   # 重置密码
bash <(curl -fsSL .../install.sh) uninstall        # 卸载
```

## 使用

- 添加：监听端口 31400、结束端口 31409、目标 `10.8.0.2:31400` → 一次生成 10 条一一对应的转发
- 「开机自启」开关：开启的规则会在系统重启、面板重启后自动拉起；关闭则需手动启动
- 配置文件：`/opt/socat-panel/panel.json`，日志：`/opt/socat-panel/socat.log`

```bash
systemctl status socat-panel
journalctl -u socat-panel -f
```

## 安全提示

面板默认是 HTTP 明文。公网使用请放到 Nginx/Caddy 的 HTTPS 反代后面，或设置
`PANEL_HOST=127.0.0.1` 并通过 SSH 隧道访问。面板能开放服务器端口，请使用强密码。

## 本地运行

```bash
python3 app.py --host 127.0.0.1 --port 8080
```

## License

MIT
