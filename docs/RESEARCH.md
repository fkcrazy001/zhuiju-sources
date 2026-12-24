# 影视仓类（TVBox 生态）开源方案调研

> 日期：2026-12-24。结论基于各 GitHub 仓库现状与社区资料，链接见文末。

## 一句话结论

**首选 FongMi/TV（影视TV）生态**——功能最全、维护最活跃、生态兼容性最好（TVBox JSON 配置 + jar/dex 爬虫 + JS + Python）。
想"改源码"有两条路：
1. 直接用官方 APK（不用编译），需要改代码时再 fork **motao123/webtv（WebHomeTV）**——它把 FongMi 缺的私有依赖 `lib-*.aar` 都放进了仓库，clone 下来就能编；
2. 或者 fork **q215613905/TVBoxOS / takagen99/Box**（纯 Java、代码量小、自带预编译依赖），最适合"小修改"，但界面老、targetSdk 偏旧。

**影视仓本身闭源**，没有公开仓库；它 ≈ TVBox + 多仓管理 + 更面向电视的 UI。

## 方案对比

| 项目 | 协议 | Star | 最近更新 | 语言/技术栈 | 配置兼容 | 源码可直接编译 | 说明 |
|---|---|---|---|---|---|---|---|
| [FongMi/TV](https://github.com/FongMi/TV)（影视TV） | GPL-3.0 | ~11.2k | 活跃，Release 5.9.9（2026-12） | Java / Android（leanback + mobile） | TVBox JSON、`csp_` jar/dex、JS(QuickJS/Node)、Python | ❌ 需补 `lib-*.aar`（公开源最高可编到 5.6.1） | 遥控器体验、弹幕、直播/EPG、DLNA、网页遥控最完整；有官方 TV/手机 APK |
| [motao123/webtv](https://github.com/motao123/webtv)（WebHomeTV） | GPL-3.0 | ~254 | 活跃，v5.17.14 | FongMi 二开，Java 21 | 同上 + WebHome 自定义首页 | ✅ 依赖已 vendored（`third_party/`），CI 产 10 个变体 | 想改 FongMi 系代码的最佳起点；package 仍是 `com.fongmi.android.tv` |
| [Silent1566/webhtv](https://github.com/Silent1566/webhtv) | GPL-3.0 | ~904 | 活跃 | FongMi（WebHomeTV）二开 | 同上 | ✅ | 另一支 WebHomeTV 二开，功能更杂（同步/代理/Nostr 等） |
| [q215613905/TVBoxOS](https://github.com/q215613905/TVBoxOS)（白壳/俊版） | AGPL-3.0 | ~3.2k | 2026-11 | 纯 Java，Android Studio 工程 | TVBox JSON、jar、QuickJS(js)、Python(pyramid) | ✅ 自带 jar/so；python flavor 需 Python 3.8 并改 Windows 路径，`java` flavor 可直接编 | 代码简单、改 UI/逻辑最快；minSdk 19/21，targetSdk 28 |
| [takagen99/Box](https://github.com/takagen99/Box)（黑壳/T版） | AGPL-3.0 | ~3.2k | 2026-02 | 纯 Java | 同上 | ✅ 同上 | 功能比俊版多，更新放缓 |
| [upchr/meow](https://github.com/upchr/meow)（猫窝） | GPL-3.0 | ~94 | 活跃（v1.2.x/1.3.x） | WebView + 本地 ExoPlayer + Java 宿主 | TVBox/Fongmi/CatVod 配置、drpy、Python | 部分（文档齐全，AI 驱动开发） | 跨端（TV/PC/Web/iOS），社区小 |
| [XiaochangXu/AVBox](https://github.com/XiaochangXu/AVBox) | AGPL-3.0 | ~972 | 仅 5 次提交 | Kotlin Multiplatform + Compose Material3 | 部分 | 早期 | 界面新，暂无 Release |
| [recloudstream/cloudstream](https://github.com/recloudstream/cloudstream) | GPL-3.0 | ~11.7k | 活跃 | Kotlin | ❌ 不兼容 TVBox 配置，扩展用 Kotlin 写 | ✅ | 扩展体系完全不同，支持 TV |
| Jellyfin / Kodi | GPL/… | — | — | — | 不适用 | — | 自建媒体库 / 插件体系，不是"导入第三方源"的聚合壳 |

## 关键事实

- 原始 `CatVodTVOfficial/TVBoxOSC` 仓库已删除（404）；现有都是它的 fork 或衍生。
- FongMi/TV 的 `app/libs/lib-*.aar` 被 `.gitignore` 忽略（来自作者未公开的 media3 fork），裸 clone 会报 `package androidx.media3.* does not exist`；社区流水线 [xiane9976/FongMi-TV-Build](https://github.com/xiane9976/FongMi-TV-Build) 从 `FongMi/media` 编译 20 个 AAR，但 2026-08 起上游引用了未公开的 libass 类，公开源最高只能编到 5.6.1（官方 Release 已到 5.9.9）。
- `j4Uq/TVBoxOSC` 只是用 Actions 自动构建白壳/黑壳 APK 的仓库，不含源码。
- 多仓：FongMi 支持 `urls` 多线路；影视仓私有的 `storeHouse` 多仓字段 FongMi 明确不做（issue #725）。
- 协议：GPL/AGPL 只要求"分发修改版时开源"。只在自己电视上装随便改；把改好的 APK 发出去就必须公开源码。
- 合规：这类 App 都是空壳，内容全靠配置源；网上流传的第三方源多含盗版内容，自行注意。

## 推荐路线（针对"小修改就能用"）

1. **先零成本验证**：TV 装官方 `FongMi/Release` 的 `leanback-arm64_v8a.apk`（32 位老电视用 `leanback-armeabi_v7a.apk`），导入你自己的 TVBox/FongMi 配置确认可用。
2. **要改代码**：
   - 想贴着上游、功能全 → fork `motao123/webtv`，改品牌/图标/默认配置/首页；
   - 想代码简单好改 → fork `q215613905/TVBoxOS`，编 `java` flavor（免 Python）。
3. **本机环境**：当前 Mac 只有 Java 15，没有 Android Studio / Android SDK / adb。需要装 Android Studio（含 SDK 37 + build-tools 37 + JDK 21）或用 GitHub Actions 云构建。

## 配置格式速览（TVBox 方言）

```json
{
  "spider": "https://example.com/spider.jar;md5;<32位md5>",
  "wallpaper": "...",
  "sites": [
    { "key": "site1", "name": "站点名", "type": 3, "api": "csp_ClassName", "searchable": 1, "quickSearch": 1 },
    { "key": "site2", "name": "JS站", "type": 3, "api": "csp_Drpy", "ext": "https://example.com/rule.js" }
  ],
  "parses": [],
  "lives": [],
  "rules": [],
  "doh": []
}
```

- `type: 3` 为爬虫站，`api: csp_XXX` 对应 spider jar 里的类；js/python 源由各客户端内置引擎（QuickJS/drpy/Chaquopy 等）执行。
- spider jar 必须带 `;md5;xxx` 才会更新缓存。
- 爬虫开发参考：[FongMi/CatVodSpider](https://github.com/FongMi/CatVodSpider)。

## 参考链接

- https://github.com/FongMi/TV ・ https://github.com/FongMi/CatVodSpider ・ https://github.com/FongMi/Release ・ https://fongmi.github.io/TV
- https://github.com/motao123/webtv ・ https://github.com/Silent1566/webhtv
- https://github.com/q215613905/TVBoxOS ・ https://github.com/takagen99/Box ・ https://github.com/j4Uq/TVBoxOSC
- https://github.com/xiane9976/FongMi-TV-Build ・ https://github.com/FongMi/media
- https://github.com/upchr/meow ・ https://github.com/XiaochangXu/AVBox ・ https://github.com/recloudstream/cloudstream
- https://github.com/jiji262/awesome-tvbox ・ https://github.com/youhunwl/TVAPP ・ https://github.com/FongMi/TV/issues/725

## 源兼容性实测（2026-12-24，FongMi/TV `fongmi` 分支源码核对）

结论：**单仓 + `urls` 多仓都原生支持**。

- 单仓 = 标准 TVBox JSON（`spider` / `sites` / `parses` / `lives` / `rules` / `doh` / `headers` / `proxy`），
  `csp_XXX` 走 spider jar（支持 `./jar/x.jar` 相对路径和 `;md5;` 后缀），`./lib/drpy` 等 JS 规则走 QuickJS 运行时。
  实测样本：肥猫(43 站)、王二小(99)、菜妮丝(37，jar+md5)、dxawi(48)、俊佬(24，`./jar/top98_1.jar`)、
  高天流云 js.json(298 站，其中 223 个 drpy JS + 71 个 csp)、小盒子 xhz(54，带 `//` 注释)、
  分享 000.json(182，带 `//` 注释) 均为可解析的 TVBox 方言；Gson lenient 模式能容忍 `//` 注释。
- 多仓 = `{"urls":[{"name":"...","url":"..."}]}`：`VodConfig.checkJson()` 检测到 `urls` 后经 `Depot.arrayFrom()` 解析，
  `parseDepot()` 为每条线路建一条 Config 记录，自动加载第一条并删除多仓条目本身；其余线路在"配置"列表里切换。
  实测：游魂 `tv/dc`、小盒子 `xhztv.top/dc/` 与 `DC.txt`、拾光 `dc.txt` 都是 `urls` 格式。
- ❌ 不支持：影视仓私有的 `storeHouse` 多仓字段（issue #725，作者回复"暂时不考虑"）。
- ⚠️ 运行时模块：FongMi 5.9.x 未内置 QuickJS/Python/Node/MPV 引擎（settings.gradle 只含 `:app`、`:catvod`），
  首次用到时按 manifest 里的 `runtimeCatalog`（默认 `https://github.com/FongMi/Release/releases/download/module/catalog.json`）
  下载并安装 `runtime-*.apk`。电视无法访问 GitHub 时需代理，或编译时用 `-PtvRuntimeCatalog=<镜像地址>`。
- 探测到失效的样本地址（与客户端无关）：饭太硬返回图片、摸鱼儿超时、9877 潇洒单仓空响应、
  南风 XC.json 返回十六进制密文（非标准 JSON）。

源码位置：`app/src/main/java/com/fongmi/android/tv/api/config/VodConfig.java`（checkJson/parseDepot）、
`app/src/main/java/com/fongmi/android/tv/bean/Depot.java`、`app/src/main/java/com/fongmi/android/tv/utils/RuntimeInstaller.java`
