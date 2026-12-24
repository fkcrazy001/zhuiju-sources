# zhuiju-sources

把两个社区仓库的数据同步成 **WebHomeTV / FongMi** 可直接导入的配置 + 给小白看的软件下载页，并部署到 **GitHub Pages**：

- [laoma528/awesome-zhuiju-free](https://github.com/laoma528/awesome-zhuiju-free)（CC BY 4.0）：TVBox 配置地址、直播源、软件条目
- [youhunwl/TVAPP](https://github.com/youhunwl/TVAPP)（Apache-2.0）：接口源、直播源、软件一览表（含 APK 下载链接）

**配置入口（首页）：<https://fkcrazy001.github.io/zhuiju-sources/>**

## 它做什么

```
awesome-zhuiju-free/resources/resources.json     youhunwl/TVAPP/README.md
  (tvbox_config / subscription / player)          (应用表 + 接口源 + 直播源)
        │  (每天 10:00 自动拉取)                          │
        └──────────────────┬──────────────────────────────┘
                           ▼
sync_sources.py  ── 源：按规范化 URL 去重合并；TVAPP 收录但本机探测失败也保留（国内网络可能可访问）
        │           软件：两仓库同名软件合并（别名归并），比较版本号保留较新的那个
        │                开源软件优先展示；给每款软件配了小白说明
        │           清洗模式：剔除 hosts/doh/proxy/spider，只留 type 0/1 采集站
        ▼
out/
 ├─ index.html                     首页：① 这是干什么的 ② 下载软件入口 ③ 三个源的区别（不放报告，保持简短）
 ├─ apps.html / apps.json          软件下载页：开源优先推荐 + 每款软件的小白说明与下载链接
 ├─ zhuiju-vod-multi.json         透传多仓（{"urls":[...]}）
 ├─ zhuiju-vod-clean-multi.json   清洗多仓（指向同站点下的 clean/*.json）
 ├─ clean/*.json                  清洗后的单仓配置（无 hosts/doh/proxy/spider，仅 CMS 采集站）
 ├─ zhuiju-live.json              {"lives":[...]} 直播源配置
 ├─ apk/*.apk                     本站托管的开源推荐软件 APK（仅部署时下载到 artifact，不进 git）
 ├─ report.html                   探测报告页（点首页「查看探测报告 →」跳转）
 └─ report.md                     探测报告原始 Markdown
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
   | 首页（三步说明 + 三个源） | `https://fkcrazy001.github.io/zhuiju-sources/` |
   | 软件下载页（开源优先 + 小白说明） | `https://fkcrazy001.github.io/zhuiju-sources/apps.html` |
   | 软件数据 JSON | `https://fkcrazy001.github.io/zhuiju-sources/apps.json` |
   | ① 透传（源最多，含 jar；配置里的 hosts/doh/proxy 会生效） | `https://fkcrazy001.github.io/zhuiju-sources/zhuiju-vod-multi.json` |
   | ② 清洗（无 hosts/doh/proxy/spider，仅 CMS 采集站，源较少） | `https://fkcrazy001.github.io/zhuiju-sources/zhuiju-vod-clean-multi.json` |
   | ③ 直播 | `https://fkcrazy001.github.io/zhuiju-sources/zhuiju-live.json` |
   | 探测报告页 | `https://fkcrazy001.github.io/zhuiju-sources/report.html` |
  | 探测报告原始文本 | `https://fkcrazy001.github.io/zhuiju-sources/report.md` |

## 数据合并规则

- **源去重**：URL 规范化（协议/域名小写、IDN 转 punycode、去默认端口、去末尾 `/`、修正 `https:/` 笔误）后去重；
  TVAPP 里的地址**全部保留**，即使本机探测失败也会进 `zhuiju-vod-multi.json`（备注标「本机探测失败，仍保留，国内网络或可访问」）；
  追剧指南的地址仍只保留探测通过（single/multi）的。
- **软件合并**：按软件名去重（`FongMi 蜂蜜`/`FongMi影视`/`FongMi 影视` → `fongmi影视`，`羊壳 PeekPro` → `peekpro` 等别名归并），
  同名软件比较版本号（取数字段比较），保留较新的那个作为主下载链接，另一个放进 `alt_urls`（页面显示「其他下载来源」）；
  没版本的条目让位给有版本的条目。
- **小白说明**：脚本里的 `APP_DESC` 字典按归一化软件名提供白话说明 + 标签（空壳·要填源 / 内置源·装完就能看 / 老电视专用 / 播放器），
  没收录的软件回退到上游备注。
- **开源优先**：软件页把源码开源（🟢/🟡）的影视盒子排到最前，其余按原仓库顺序。

## 两种输出模式

| 模式 | 说明 |
|---|---|
| 透传 | `urls` 直接指向上游列出的各配置地址；原配置里的 `hosts/doh/proxy/spider` 原样生效（WebHomeTV 在加载远程 jar 前会弹「远程依赖确认」） |
| 清洗 | 脚本下载每个配置，删掉 `hosts/doh/proxy/rules/ads/headers/spider/lives`，站点只保留 `type: 0/1`（纯 HTTP 苹果 CMS 采集站），再放到 `clean/` 托管。**完全不执行第三方 jar**，代价是大量 `csp_` 站点被剔除 |

## APK 镜像（只镜像开源推荐，部署时默认开启）

workflow 传 `--mirror-apk` 后，`sync_sources.py` 会把「优先推荐 · 开源软件」里能从上游仓库自动拿到的 APK 下载到 `out/apk/`，
并把软件页对应卡片的按钮改成站内链接（带「本站下载」标记，点击直接下载，不再跳 GitHub）：

| 软件 | 镜像的文件 | 约大小 |
|---|---|---|
| TVBox（白壳 / 黑壳） | 黑壳 arm64 / armeabi java、白壳 java / java32（4 个） | 106 MB |
| FongMi影视 | 仓库内 v5.6.3 电视版 64位 / 32位（最新 5.9.8 只在网盘，拿不到） | 172 MB |
| XMBOX | 电视版 64位 / 32位（leanback-arm64_v8a / v7a） | 72 MB |
| 猫窝Meow | GitHub 最新 Release 的 `MeowTV_02_tv_*.apk` | ~30 MB |

合计约 380 MB，在 GitHub Pages 1 GB 站点软上限内；每月 100 GB 流量软上限，30 MB 的 APK 约能下 3000 次。

为什么不全部镜像：影视+播放器全量约 1.6 GB，会超 Pages 1 GB 上限；FongMi 5.9.8、WebHomeTV、PeekPro 等最新版只放在夸克/UC 网盘，
Actions 自动拿不到；内置源/魔改类 APK 搬进自己仓库分发等于你成为分发者，版权/DMCA 风险更高。所以其余软件保持原仓库链接，
按钮文字为「去原仓库下载」。

- APK 只在每次部署的 Pages artifact 里，**不提交进 git**（`out/` 已忽略），仓库体积不会膨胀。
- 修改镜像名单：编辑 `sync_sources.py` 里的 `MIRROR_PLAN`（按软件 `key`，支持正则挑文件 / GitHub Release 资产正则）；体积上限用 `--mirror-max-mb`。
- Actions 里通过 `GITHUB_TOKEN` 调 GitHub API 列目录/查 Release，避免匿名限流；本地不带 `--mirror-apk` 运行时不会下载 APK，链接仍指向上游。
- 本地调试镜像可加 `--mirror-tree tree.json`（`{repo: [{path,size}]}`）绕过 API 列目录。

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
- 第三方配置源时活时死、版权风险高（上游自己标了 `copyright: high`）；上游数据为 CC BY 4.0 / Apache-2.0，输出已在 `_meta`、页面和 `report.md` 里保留署名。
- 软件页下载链接：开源推荐软件由本站托管镜像（见上节），其余仍为原仓库/网盘链接；都提示用户不要向任何软件付费。
- WebHomeTV 的 `urls` 多仓沿用 FongMi `VodConfig.parseDepot()` 逻辑：导入后每条线路展开为一条配置，第一条自动加载，其余在配置列表里切换。
- 上游数据源本身每天有 Actions 做可用性检查；本仓库的探测来自 GitHub Actions runner（海外网络），
  你在国内电视上的实际连通性可能不同，以电视实测为准。
