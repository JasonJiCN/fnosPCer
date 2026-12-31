# 飞牛云盘（fnosPCer）

一款基于 **Tauri 2 + React 19 + Rust** 的飞牛 NAS / 通用远程存储桌面客户端：通过 WebDAV、SFTP、FTP/FTPS 管理服务器连接，浏览远程文件，并在本机与服务器之间进行可靠的多段并发上传、下载与断点续传。

> 当前版本：`0.3.0`（版本号与 `package.json`、`Cargo.toml`、`src-tauri/tauri.conf.json` 保持一致）

![飞牛云盘应用图标](assets/app.png)

## 界面截图

仓库当前只包含应用图标与 Logo（`assets/app.png`、`public/logo.png`），**尚未收录实际运行界面截图**。如需补充，可将截图保存为 `docs/images/screenshot-main.png`（以及 `screenshot-transfers.png` 等），然后在下方取消注释并替换为实际文件：

```markdown
<!-- ![主界面](docs/images/screenshot-main.png) -->
<!-- ![传输列表](docs/images/screenshot-transfers.png) -->
```

请勿引用不存在的图片路径；新增截图后建议使用相对路径以便在 GitHub 上直接显示。

## 功能特性

- **多协议连接管理**
  - 支持 WebDAV（HTTP / HTTPS，可选忽略自签名证书错误）、SFTP（SSH 密码认证）、FTP、FTPS（TLS 加密，990 为隐式 TLS 默认端口）。
  - 支持新增、编辑、删除、测试连接；连接信息与密码持久化保存在本地。
- **远程文件浏览与操作**
  - 目录列表、路径面包屑导航、名称搜索、多选、右键菜单。
  - 新建文件夹、重命名、删除、移动到指定目录、刷新。
  - 支持从系统文件管理器拖拽文件/文件夹到窗口上传。
- **上传 / 下载 / 文件夹传输**
  - 支持多文件、文件夹以及拖拽上传；文件夹按需逐层展开，不会一次性遍历整棵目录树。
  - 下载支持多段并发，默认每任务 4 段（受任务并发数与总段数上限约束）；小文件自动使用单段。
  - 下载写入 `.fnpart` 临时文件，完成后原子重命名；取消任务时会清理对应临时文件。
  - 上传先写入远程 `.fnpart` 临时文件，完成后 `MOVE`/重命名为目标文件，暂停/重试可从已有偏移继续。
- **断点续传与 WebDAV 降级**
  - SFTP / FTP / FTPS 支持基于随机写或 `REST` 的断点续传。
  - WebDAV 协议本身没有标准的断点续传语义：首次上传前会用一个临时探测文件实测服务器是否真正支持 `Content-Range` 追加写（先写 16 字节，再用 `Content-Range` 追加 2 字节并校验总长度为 18 字节）。
  - 若服务器（例如部分 fnOS WebDAV 配置）忽略 `Content-Range` 直接整文件覆盖，则自动判定为不支持，连接被标记为 `partial_put = false`，任务降级为整文件流式上传，并在界面显示“上传不支持续传”提示，避免续传破坏文件。
- **同名冲突策略**
  - 上传遇到同名文件时按设置处理：`skip`（跳过已有文件）、`overwrite`（覆盖已有文件）、`rename`（自动重命名，默认）。
- **失败自动重试**
  - 传输失败时最多重试 4 次（`MAX_RETRIES = 4`），采用指数退避（上限约 10 秒）。
- **任务持久化与恢复**
  - 任务记录持久化到 SQLite（`tasks.db`，WAL 模式），每 2 秒批量落盘脏任务。
  - 启动时载入历史任务：若开启“自动继续未完成的传输”，上次运行中/暂停的任务会重新排队；否则恢复为暂停状态。
  - 传输列表支持按“全部 / 下载 / 上传”过滤、查看速度与进度、暂停/继续/重试/取消/移除、打开本地文件位置。
  - 清理菜单支持“清理全部（仅已结束任务）”“清理已完成（仅成功完成）”“清理失败（仅失败任务）”，不会误删进行中/等待中/已暂停任务。
- **桌面集成**
  - 系统托盘：显示主窗口、全部暂停、全部开始、退出。
  - 关闭窗口时收起到托盘（可在设置中关闭）。
  - 开机自启（当前仅 macOS 通过 LaunchAgent 实现）。
- **本地凭据加密**
  - 连接密码使用与 Python `cryptography.Fernet` 兼容的 Fernet 方案（AES-128-CBC + HMAC-SHA256）加密存储，兼容 Python 版已有的 `secret.key` 与 `connections.json`。

## 技术栈

| 层次 | 技术 |
| --- | --- |
| 前端 | React 19、TypeScript 5.7、Vite 6、Tailwind CSS 3.4、Radix UI（checkbox / context-menu / dialog / dropdown-menu / label / progress / select / separator / switch / tabs / tooltip）、lucide-react |
| 桌面壳 | Tauri 2（`@tauri-apps/api` 2.2、`@tauri-apps/cli` 2.2；Rust 侧 `tauri = 2`，启用 `tray-icon`、`image-png`） |
| 核心库 crate | `fnos-pcer`（库名 `fnos_pcer_lib`，version `0.3.0`） |
| 网络与存储 | `reqwest`（rustls）、`quick-xml`、`ssh2`（vendored OpenSSL）、`suppaftp`（native-tls）、`rusqlite`（bundled SQLite） |
| 加密与序列化 | `aes`、`cbc`、`hmac`、`sha2`、`base64`、`rand`、`serde` / `serde_json`、`uuid` |

## 目录结构

```text
fnosPCer/
├── .github/workflows/release.yml   # GitHub Actions：三平台构建校验 + tag 发布
├── assets/                         # 应用图标与捐赠二维码（assets/donate.jpg）
├── public/                         # 前端静态资源（logo.png）
├── examples/                       # 开发用探测程序（backend_probe.rs、engine_probe.rs）
├── src/                            # Rust 核心库 fnos-pcer
│   ├── lib.rs                      # 模块入口
│   ├── models.rs                   # 连接、协议、任务、状态等数据模型
│   ├── config.rs                   # connections.json / settings.json 读写
│   ├── crypto.rs                   # 兼容 Fernet 的本地加密
│   ├── paths.rs                    # 应用数据目录与默认路径
│   ├── db.rs                       # SQLite 任务持久化
│   ├── backends/                   # WebDAV / SFTP / FTP / FTPS 后端
│   └── transfer/mod.rs             # 传输引擎（调度、分段、续传、清理、重试）
├── src-tauri/                      # Tauri 2 桌面壳
│   ├── src/main.rs                 # 暴露给前端的 Tauri 命令、托盘、事件桥
│   ├── tauri.conf.json             # 应用与打包配置（bundle targets = "all"）
│   ├── Cargo.toml / Cargo.lock
│   ├── capabilities/               # Tauri 权限能力配置
│   ├── gen/                        # Tauri 生成的 schema
│   └── icons/                      # 各平台图标
├── src/                            # React 前端源码
│   ├── App.tsx                     # 主界面与文件操作、拖拽上传
│   ├── components/                 # Sidebar / FileTable / Transfers / TaskProvider / dialogs / ui
│   └── lib/api.ts                  # Tauri invoke/listen 封装与类型定义
├── package.json / package-lock.json
├── vite.config.ts                  # 前端构建输出到 web-dist/
├── Cargo.toml / Cargo.lock         # 核心库 crate 配置
├── build_macos.sh                  # macOS 一键打包脚本（.app + .dmg → dist/）
└── README.md
```

> 构建产物目录（`target/`、`src-tauri/target/`、`web-dist/`、`dist/`、`node_modules/` 等）已被 `.gitignore` 忽略，不应提交到仓库。

## 环境要求

- **Node.js**：建议 20 或更高版本（CI 使用 Node 22）；使用 npm。
- **Rust**：stable 工具链（`rustup` 安装），包含 `cargo`；Linux/Windows 需对应平台的 C 编译器。
- **各平台系统依赖**：
  - **macOS**：Xcode Command Line Tools（`xcode-select --install`）；Tauri 使用系统 WebKit。
  - **Windows**：Microsoft C++ Build Tools / Visual Studio（MSVC 工具链）、WebView2 Runtime（Windows 10/11 通常已内置）。由于 `ssh2` 启用了 `vendored-openssl`，如本机缺少 Perl/NASM 导致 OpenSSL 编译失败，请安装 Strawberry Perl 与 NASM。
  - **Ubuntu / Debian**（Tauri 2 官方依赖，CI 在 Ubuntu 22.04 上安装）：

    ```bash
    sudo apt-get update
    sudo apt-get install -y \
      libwebkit2gtk-4.1-dev libgtk-3-dev libayatana-appindicator3-dev \
      librsvg2-dev libssl-dev libsoup-3.0-dev libxdo-dev patchelf \
      build-essential curl wget file
    ```

## 安装与开发运行

```bash
# 安装前端依赖
npm install

# 仅启动前端开发服务器（http://localhost:1420；浏览器中无法使用 Tauri 桌面能力）
npm run dev

# 启动完整桌面应用（Tauri 会同时拉起 Vite 开发服务器）
npm run tauri dev

# 运行 Rust 核心库单元测试（仓库根目录，测试清理语义、加密往返等）
cargo test --lib

# 核心库静态检查
cargo check
```

> 在 `src-tauri/` 下执行 `cargo check` / `cargo test` 需要先满足对应平台的 Tauri 系统依赖（见上节）；只验证核心库时可在仓库根目录执行。

## 构建与打包

```bash
# 仅构建前端，产物输出到 web-dist/
npm run build

# 构建 Tauri 桌面应用（使用 tauri.conf.json 中 bundle.targets = "all"）
npm run tauri build

# 按平台指定打包格式（GitHub Actions 即采用这种方式）
npm run tauri build -- --bundles app,dmg        # macOS
npm run tauri build -- --bundles nsis,msi       # Windows
npm run tauri build -- --bundles deb,appimage   # Linux
```

各平台默认产物位置（`src-tauri/target/release/bundle/` 下）：

| 平台 | 产物路径 | 说明 |
| --- | --- | --- |
| macOS | `macos/*.app`、`dmg/*.dmg` | 也可用 `bash build_macos.sh`，脚本会额外把 `.app` 与 `.dmg` 复制到仓库根目录 `dist/飞牛云盘.app` 与 `dist/飞牛云盘.dmg` |
| Windows | `nsis/*.exe`、`msi/*.msi` | NSIS 安装包与 MSI 安装包 |
| Linux | `deb/*.deb`、`appimage/*.AppImage` | Debian 包与 AppImage |

`bash build_macos.sh` 仅适用于 macOS，会执行 `npm install` 与 `npm run tauri build` 并整理 `dist/` 产物。

## 数据与配置存储位置

应用数据目录由 `src/paths.rs` 决定，默认是系统用户数据目录下的 `fnosPCer`：

| 平台 | 默认数据目录 |
| --- | --- |
| macOS | `~/Library/Application Support/fnosPCer` |
| Windows | `%APPDATA%\fnosPCer` |
| Linux | `~/.local/share/fnosPCer` |

可通过环境变量 `FNOS_DATA_DIR` 覆盖数据目录（便于测试或多实例）。

目录内文件：

| 文件 | 作用 |
| --- | --- |
| `connections.json` | 服务器连接列表（协议、主机、端口、用户名、根路径、选项等）；密码字段加密保存 |
| `settings.json` | 应用设置（最大并发、分段数、自动续传、下载目录、关闭到托盘、开机自启、上传冲突策略） |
| `tasks.db` | SQLite 任务数据库（WAL 模式），持久化传输任务、进度、分段与状态 |
| `secret.key` | Fernet 密钥文件（32 字节随机数的 urlsafe base64）；首次保存密码时自动生成，权限为 `0600`（Unix） |

**密码加密兼容说明**：`connections.json` 中的密码使用与 Python `cryptography.Fernet` 完全兼容的格式（`0x80` 版本字节 + 时间戳 + IV + AES-128-CBC 密文 + HMAC-SHA256 标签，urlsafe base64），密钥取自 `secret.key`。因此可以直接复用 Python 版已有的 `secret.key` 与 `connections.json`；本文档不包含任何具体密钥内容。默认下载目录为系统下载目录下的 `飞牛云盘`（如 `~/Downloads/飞牛云盘`），可在设置中修改。

## 设置项说明

| 设置项 | 默认值 | 说明 |
| --- | --- | --- |
| 同时传输任务数（`maxConcurrent`） | `3` | 允许 1–16，实际调度上限受内部并发上限约束 |
| 单任务分段数（`segmentsPerTask`） | `4` | 允许 1–16；下载/分片上传按文件大小切分（最小分段 4 MiB），并受总分段数上限 128 与并发数约束，小文件自动单段 |
| 启动时自动继续未完成传输（`autoResume`） | `true` | 启动时把上次运行中/暂停的任务重新排队；关闭则恢复为暂停状态 |
| 默认下载目录（`downloadDir`） | 空（使用 `~/Downloads/飞牛云盘`） | 可在设置中选择目录 |
| 关闭窗口时收起到托盘（`closeToTray`） | `true` | 关闭窗口隐藏到托盘而不退出；托盘菜单可退出 |
| 开机自动启动（`autostart`） | `false` | 当前仅 macOS 生效（写入 `~/Library/LaunchAgents/com.fnospcer.app.plist`）；Windows/Linux 上仅保存配置 |
| 文件夹上传同名文件处理（`uploadConflict`） | `rename` | `skip` 跳过、`overwrite` 覆盖、`rename` 自动重命名（`name(1).ext` 形式） |

## 平台支持与已知限制

- **当前主要面向 macOS**：`build_macos.sh` 与开机自启（LaunchAgent）均为 macOS 专属；已提供 macOS / Windows / Linux 三平台 GitHub Actions 构建配置，但 Windows 与 Linux 的桌面集成（如自启）尚未完整实现。
- **开机自启**：仅 macOS 通过 LaunchAgent 实现，Windows/Linux 的 `apply_autostart` 目前为空操作。
- **打包目标**：`src-tauri/tauri.conf.json` 中 `bundle.targets` 为 `"all"`；CI 按平台传入 `--bundles` 以只生成对应平台安装包（macOS `app,dmg`；Windows `nsis,msi`；Linux `deb,appimage`）。
- **macOS 应用未签名/未公证**：直接从 Release 下载 `.dmg` 后若被 Gatekeeper 拦截，可在“系统设置 → 隐私与安全性”中允许打开，或使用 `xattr -dr com.apple.quarantine /Applications/飞牛云盘.app`。
- **WebDAV 断点续传**：依赖服务器真实支持 `Content-Range` 追加写；探测失败会自动降级为整文件上传并记住该连接的能力（`partial_put = false`），此时上传中断后会重新开始。
- **examples 探针**：`examples/backend_probe.rs`、`examples/engine_probe.rs` 仅用于开发调试与手工探测，不属于正式功能。
- **未声明许可证**：仓库目前没有 `LICENSE` 文件，详见下方“许可证”。

## 自动构建与发布 / CI

工作流位于 `.github/workflows/release.yml`，使用 GitHub Actions 在三个平台构建并可选发布：

- **触发条件**
  - `push` 到 `main` 分支：执行构建校验，上传各平台 artifact，不创建 Release。
  - `pull_request` 到 `main` 分支：执行构建校验。
  - `push` tag（`v*`，如 `v0.3.1`）：构建并在 GitHub 上创建/更新对应 Release，附加三平台安装包。
  - `workflow_dispatch` 手动触发：可选填写 `tag` 输入（例如 `v0.3.1`）；填写后会创建/更新 Release，留空则只构建校验。
- **构建矩阵**
  - `macos-latest`：`--bundles app,dmg`，产物 `bundle/dmg/*.dmg` 以及归档的 `bundle/fnos-pcer-macos-app.tar.gz`（由 `.app` 打包）。
  - `windows-latest`：`--bundles nsis,msi`，产物 `bundle/nsis/*.exe`、`bundle/msi/*.msi`。
  - `ubuntu-22.04`：安装 Tauri 2 所需系统依赖后 `--bundles deb,appimage`，产物 `bundle/deb/*.deb`、`bundle/appimage/*.AppImage`。
- **步骤**：checkout → Linux 系统依赖（仅 Ubuntu）→ `actions/setup-node@v4`（Node 22，启用 npm 缓存）→ `dtolnay/rust-toolchain@stable` → `Swatinem/rust-cache@v2` → `npm ci` → `npm run build` → `npm run tauri build -- <平台参数>` → 上传 artifact（`fnos-pcer-macos` / `fnos-pcer-windows` / `fnos-pcer-linux`，名称带平台后缀避免互相覆盖）→ tag 触发或手动填写 tag 时通过 `softprops/action-gh-release@v2` 创建 Release 并附加产物。
- **权限与密钥**：工作流声明 `permissions: contents: write`，使用内置 `GITHUB_TOKEN`（`${{ secrets.GITHUB_TOKEN }}`），不包含任何硬编码密钥或密码。
- **发布步骤示例**：

  ```bash
  # 更新版本号后提交并打 tag
  git tag v0.3.1
  git push origin v0.3.1
  ```

  推送 tag 后，可在仓库的 **Actions** 页面查看构建进度，在 **Releases** 页面查看各平台产物；构建过程中的临时 artifact 可在对应 workflow run 的 Artifacts 区域下载。

## 常见问题

1. **连接测试失败 / HTTPS 自签名证书报错**？
   编辑连接时开启“忽略证书错误”仅适用于自签名证书的内网环境；同时确认主机、端口、用户名密码与根路径正确。
2. **为什么 WebDAV 上传显示“不支持续传”**？
   客户端会在首次上传前探测服务器是否真正支持 `Content-Range` 追加写；若服务器忽略该头直接覆盖整文件，就会降级为整文件上传并显示提示。SFTP/FTP/FTPS 不受此限制。
3. **macOS 打开应用提示“已损坏”或无法验证开发者**？
   当前发布包未做 Apple 签名/公证，可在“隐私与安全性”中允许打开，或移除隔离属性（见上文命令）。
4. **任务列表太多导致卡顿？**
   界面最多渲染 200 行（优先显示进行中的任务），历史任务仍保存在 SQLite 中；可用“清理全部/已完成/失败”按需清理已结束任务。
5. **想重置配置或任务记录？**
   退出应用后删除对应平台数据目录下的 `connections.json`、`settings.json`、`tasks.db` 等文件（删除 `secret.key` 会导致已有加密密码无法解密，请谨慎）。
6. **Windows/Linux 构建缺少系统依赖？**
   按“环境要求”安装对应依赖；Linux 重点检查 `libwebkit2gtk-4.1-dev`、`libgtk-3-dev`、`libayatana-appindicator3-dev`、`libssl-dev`、`patchelf`。

## 贡献指引

欢迎提交 Issue 与 Pull Request：

1. Fork 仓库并基于 `main` 创建功能分支。
2. 保持代码风格与现有结构一致；涉及传输/持久化逻辑时请补充相应的 Rust 单元测试。
3. 提交前请运行：
   ```bash
   npm run build
   cargo test --lib
   cargo check
   ```
4. 请勿提交构建产物与本地数据（`target/`、`src-tauri/target/`、`web-dist/`、`dist/`、`node_modules/` 等已由 `.gitignore` 忽略）。
5. 在 PR 描述中说明变更内容、验证方式与平台环境。

## 许可证

本仓库目前**未包含 `LICENSE` 文件**，因此尚未声明具体的开源许可证（默认保留所有权利）。在作者补充许可证之前，请勿假定其适用 MIT/Apache 等任何特定许可；如需使用、分发或二次开发，请先与项目作者联系确认。

## 感谢支持 / 捐赠

本项目免费提供并公开源代码，持续的开发、测试与维护离不开每一位使用者和支持者的帮助。如果飞牛云盘对你的工作或生活有帮助，欢迎通过下方二维码自愿捐赠；所有捐赠将用于项目的持续开发、依赖升级与日常维护。捐赠完全自愿，不会影响任何功能的正常使用，也不会改变项目的免费性质。无论是否捐赠，都感谢你的关注、反馈与支持！

![捐赠二维码](assets/donate.jpg)

感谢每一位支持者！💛
