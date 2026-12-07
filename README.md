# socat-panel

带登录的 socat 端口转发 Web 管理面板。单文件、零 Python 依赖。

- 网页里增删改、启停 TCP 转发，支持端口段批量添加
- 每条规则可单独设置 **开机自启**
- 面板地址带 **随机访问路径**，路径不对一律 404
- 面板本身以 systemd 服务运行，随系统开机启动
- 自带 `socat-panel` 管理命令，随时查看访问链接

## 一键安装

用 root 执行：

```bash
bash <(curl -fsSL https://raw.githubusercontent.com/YOUR_GITHUB_USER/socat-panel/main/install.sh)
```

安装结束会打印 **面板链接、账号、随机密码**，例如：

```
面板链接: http://1.2.3.4:8080/k3x9a7q2m1z8w4tb/
账号:     admin
密码:     Xy7_pQ2mLw1A
```

> 密码只显示这一次，请立即登录并在「账号设置」里修改。链接里的 `k3x9…` 就是随机访问路径。

### 可选参数

在命令前加环境变量即可：

```bash
PANEL_PORT=9000 PANEL_USER=me bash <(curl -fsSL .../install.sh)
```

| 变量 | 默认 | 说明 |
|---|---|---|
| `PANEL_PORT` | 8080 | 面板端口 |
| `PANEL_HOST` | 0.0.0.0 | 面板监听地址，填 127.0.0.1 则只允许本机访问 |
| `PANEL_USER` | admin | 初始账号 |
| `PANEL_PASS` | 随机 | 初始密码 |
| `PANEL_PATH` | 随机 16 位 | 访问路径，只能含字母、数字、`_`、`-`，4-64 位 |

这些参数只在**首次安装**时用于生成账号、密码、路径；升级时会沿用原有的端口和监听地址。

## 访问链接丢了怎么办

在服务器上执行：

```bash
socat-panel url
```

会重新打印完整链接。

- 如果服务器在 NAT 或云主机后面，打印出来的 IP 可能是内网 IP，请换成公网 IP 访问。
- 怀疑链接泄露：执行 `socat-panel reset-path`，会生成新的随机路径，旧链接立即失效。

## 管理命令

安装后服务器上多了 `socat-panel` 命令（需 root）：

| 命令 | 作用 |
|---|---|
| `socat-panel url` | 显示面板访问链接 |
| `socat-panel reset-path` | 重新生成随机访问路径，旧链接失效 |
| `socat-panel reset-password` | 重置管理员密码并显示新密码 |
| `socat-panel status` / `start` / `stop` / `restart` | 管理面板服务 |
| `socat-panel logs` | 查看面板运行日志 |
| `socat-panel uninstall` | 卸载（会删除所有转发规则） |
| `socat-panel help` | 显示帮助 |

升级：重新执行一键安装命令，账号、密码、访问路径和规则都会保留。

## 使用

1. 浏览器打开面板链接，用账号密码登录。
2. 在「添加转发」里填写监听端口、目标地址、目标端口，点「添加」。
3. 批量添加：监听端口 31400、结束端口 31409、目标 `10.8.0.2:31400`，一次生成 10 条一一对应的规则。
4. 每条规则的「开机自启」开关：开启的规则会在服务器或面板重启后自动拉起，关闭的需手动启动。

文件位置：配置 `/opt/socat-panel/panel.json`，转发日志 `/opt/socat-panel/socat.log`。

## 安全说明

- **随机访问路径**：除了正确的路径，其它任何地址都返回 404，别人扫到端口也看不到登录页。它是额外一层保护，不能代替强密码。
- 登录有失败次数限制：同一 IP 连续失败 5 次会被锁定 10 分钟。
- 面板默认是 HTTP 明文，链接和密码在公网传输时可能被窃听。公网使用请放到 Nginx/Caddy 的 HTTPS 反代后面，或安装时设置 `PANEL_HOST=127.0.0.1` 并通过 SSH 隧道访问。
- 记得在云厂商安全组和系统防火墙里放行面板端口和转发端口。

## 本地运行

```bash
python3 app.py --host 127.0.0.1 --port 8080
python3 app.py --show-url
```

## License

MIT
