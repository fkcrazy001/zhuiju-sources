# zhuiju-sources

把 [laoma528/awesome-zhuiju-free](https://github.com/laoma528/awesome-zhuiju-free)（CC BY 4.0）里每天更新的
TVBox 配置地址 / 直播源同步成 **WebHomeTV / FongMi** 可直接导入的配置，并部署到 **GitHub Pages**。

**配置入口（首页）：<https://fkcrazy001.github.io/zhuiju-sources/>**

## 它做什么

```
awesome-zhuiju-free/resources/resources.json
        │  (每天 10:00 自动拉取)
        ▼
sync_sources.py  ── 筛选 tvbox_config / subscription 分类
        │           下载每个配置、探测可用性、统计 jar/js/py/http 站点
        │           清洗模式下剔除 hosts/doh/proxy/spider，只留 type 0/1 采集站
        ▼
out/
 ├─ index.html                     首页：三项配置入口 + 内嵌探测报告（站点数/风险字段/清洗明细）
 ├─ zhuiju-vod-multi.json         透传多仓（{"urls":[...]}，直接指向上游各配置）
 ├─ zhuiju-vod-clean-multi.json   清洗多仓（指向同站点下的 clean/*.json）
 ├─ clean/*.json                  清洗后的单仓配置（无 hosts/doh/proxy/spider，仅 CMS 采集站）
 ├─ zhuiju-live.json              {"lives":[...]} 直播源配置
 └─ report.md                     探测报告（站点数、风险字段、清洗明细）
        │  GitHub Actions → artifact → deploy-pages
        ▼
https://fkcrazy001.github.io/zhuiju-sources/
```

## 目录结构

| 路径 | 说明 |
|---|---|
| `sync_sources.py` | 同步脚本，仅依赖 Python 3 标准库 |
| `.github/workflows/sync-sources.yml` | 每天 10:00 (CST) / 手动 / push main 触发：同步 + 部署 Pages |
| `publish.sh` | 一键 `git init` + 提交 + 推送到你的 GitHub 仓库 |
| `docs/RESEARCH.md` | 之前的调研记录（TVBox 生态、FongMi/TV 源兼容性实测） |
| `out/` | 生成物（已 `.gitignore`，靠 Actions 部署，不进仓库） |

## 部署步骤（只需一次）

1. 在 GitHub 新建一个**公开**仓库（免费账号 Pages 只对公开仓库开放，否则电视端访问不了）。
2. 本地执行：

   ```bash
   cd /Users/admin/code/tvbox
   ./publish.sh https://github.com/fkcrazy001/zhuiju-sources.git
   ```

3. 仓库 **Settings → Pages → Build and deployment → Source** 选 **GitHub Actions**。
   （不做这一步，deploy 会报 `Get Pages site failed`。）
4. **Actions** → `Sync zhuiju sources & deploy Pages` → **Run workflow**。等它变绿，首版就上线了；
   之后每天北京时间 10:00 自动更新，push 到 main 也会触发。
5. 打开首页，三项配置的地址和用途都在那里：
   **https://fkcrazy001.github.io/zhuiju-sources/** ，或者直接把地址粘进 WebHomeTV：

   | 用途 | 地址 |
   |---|---|
   | 首页（三项入口 + 内嵌探测报告） | `https://fkcrazy001.github.io/zhuiju-sources/` |
   | ① 透传（源最多，含 jar；配置里的 hosts/doh/proxy 会生效） | `https://fkcrazy001.github.io/zhuiju-sources/zhuiju-vod-multi.json` |
   | ② 清洗（无 hosts/doh/proxy/spider，仅 CMS 采集站，源较少） | `https://fkcrazy001.github.io/zhuiju-sources/zhuiju-vod-clean-multi.json` |
   | ③ 直播 | `https://fkcrazy001.github.io/zhuiju-sources/zhuiju-live.json` |
   | 探测报告 | `https://fkcrazy001.github.io/zhuiju-sources/report.md` |

## 两种输出模式

| 模式 | 说明 |
|---|---|
| 透传 | `urls` 直接指向上游列出的各配置地址；原配置里的 `hosts/doh/proxy/spider` 原样生效（WebHomeTV 在加载远程 jar 前会弹「远程依赖确认」） |
| 清洗 | 脚本下载每个配置，删掉 `hosts/doh/proxy/rules/ads/headers/spider/lives`，站点只保留 `type: 0/1`（纯 HTTP 苹果 CMS 采集站），再放到 `clean/` 托管。**完全不执行第三方 jar**，代价是大量 `csp_` 站点被剔除 |

## 本地运行 / 局域网调试

```bash
cd /Users/admin/code/tvbox
python3 sync_sources.py                        # 生成 out/
python3 sync_sources.py --src <resources.json> --timeout 12 --workers 8 --no-probe
python3 -m http.server 8000 --directory out    # 电视填 http://<Mac局域网IP>:8000/zhuiju-vod-multi.json
```

清洗模式在本地测时，`clean/` 里的 URL 是按 `--base-url` 拼的，本地默认是占位符；部署到 Pages 后由 workflow 自动填对。

## 自定义域名（可选）

Settings → Pages → Custom domain 填好域名并配 DNS 后，到 **Settings → Secrets and variables → Actions → Variables**
新增 `PAGES_BASE_URL`（如 `https://tv.example.com`），workflow 会用它作为清洗多仓的 base URL。

## 注意事项

- Pages 走 CDN，同步后生效有几分钟延迟（一般 <10 分钟）；免费账号软限制 1 GB 站点 / 100 GB 月流量 / ~10 次部署每小时，够用。
- Pages 在国内一般比 `raw.githubusercontent.com` 稳，但不保证；被墙就绑自定义域名，或改用 `https://gh-proxy.com/<raw地址>` 方案。
- 第三方配置源时活时死、版权风险高（上游自己标了 `copyright: high`）；上游数据为 CC BY 4.0，输出已在 `_meta` 和 `report.md` 里保留署名。
- WebHomeTV 的 `urls` 多仓沿用 FongMi `VodConfig.parseDepot()` 逻辑：导入后每条线路展开为一条配置，第一条自动加载，其余在配置列表里切换。
- 上游数据源本身每天有 Actions 做可用性检查；本仓库的探测来自 GitHub Actions runner（海外网络），
  你在国内电视上的实际连通性可能不同，以电视实测为准。
