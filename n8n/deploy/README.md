# n8n 搬到你那台服务器 · 操作清单

> 目标：`https://n8n.kyauo6767.cn` 能跑 n8n，且只有 127.0.0.1:5678 对内容器暴露。
> 前置：服务器已装 docker + docker compose；`kyauo6767.cn` 的 DNS 里加一条 `n8n` 的 A 记录指向服务器 IP。

---

## 0. 你只需要给我四样东西

| 项 | 例 |
|---|---|
| 服务器 IP | `1.2.3.4` |
| SSH 端口 | `22` |
| 用户名 | `root` 或 `ubuntu` |
| 登录方式 | 密钥文件路径，或密码 |

不给也行——下面每一步我都写成了可直接粘的命令，你贴完把输出发我。

---

## 1. 传文件

```bash
# 本机（Windows PowerShell）
scp -P <PORT> "C:\Users\xiaox\Desktop\dsh\05-项目\小车\hara-sim\n8n\deploy\docker-compose.yml" <USER>@<IP>:/tmp/
```

## 2. 起容器

```bash
sudo mkdir -p /opt/hara-n8n && cd /opt/hara-n8n
sudo mv /tmp/docker-compose.yml .
sudo docker compose up -d
sudo docker compose ps
curl -s http://127.0.0.1:5678/healthz      # 期望 {"status":"ok"}
```

## 3. 反代 + 证书

```bash
sudo cp nginx-n8n.conf.example /etc/nginx/conf.d/n8n.conf
sudo nginx -t && sudo systemctl reload nginx
sudo certbot --nginx -d n8n.kyauo6767.cn
```

## 4. 首次登录

浏览器打开 `https://n8n.kyauo6767.cn` → 建 owner 账号（**这是唯一有管理权限的账号，密码记到密码器里**）。

## 5. 导入并激活 NP-01 工作流

```bash
sudo docker cp webhook-np01.json hara-n8n:/tmp/wf.json
sudo docker exec hara-n8n n8n import:workflow --input=/tmp/wf.json
sudo docker exec hara-n8n n8n list:workflow          # 拿 ID
sudo docker exec hara-n8n n8n update:workflow --id=<ID> --active=true
sudo docker restart hara-n8n
curl -X POST https://n8n.kyauo6767.cn/webhook/hara-goal \
  -H 'Content-Type: application/json' \
  -d '{"goal_id":"G-SMOKE-001","issuer":"central","holder":"A","auth_ref":"tok_x"}'
```

> 注意：NP-01 工作流里的回调地址现在写的是 `http://host.docker.internal:8765/...`（本机调试用）。
> 搬到服务器后 container 里没有这个主机名，**必须先把它改成 HARA 的真实回调地址**，否则工作流会 500。

---

## 6. 回滚

```bash
sudo docker compose down            # 停
sudo docker compose down -v         # 连数据卷一起删（会丢工作流）
sudo rm /etc/nginx/conf.d/n8n.conf && sudo systemctl reload nginx
```

---

## 7. 两个中国大陆的现实约束

1. **备案**：`kyauo6767.cn` 若指向大陆节点，80/443 对外服务需要备案。没备案就先：
   - 用香港/海外节点，或
   - 先用非标端口（如 `8443`）并把 nginx 的 listen 改掉，或
   - 先完成备案再上线
2. **不要让 n8n 的 5678 直接对公网**。compose 里已经只绑 `127.0.0.1`，别改。

---

## 8. 搬迁后要重做的三件事

- `WEBHOOK_URL` 改成真实域名（compose 里已写好，确认一次）
- NP-01 工作流的回调地址改成 HARA 侧真实地址
- 把「索引刷新」那个定时任务改写成一个 n8n Schedule 触发节点（第一步验证，跑坏了无害）
