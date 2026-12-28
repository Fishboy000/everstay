# Everstay 一键安装包（Windows）

本目录是安装包构建器，不把构建产物提交进 Git。

## 构建

在开源版根目录执行：

```bat
.venv\Scripts\python.exe installer\build_installer.py --clean
```

产物：

- `dist\Everstay-Setup-<VERSION>-win64.exe`
- `dist\Everstay-Setup-<VERSION>-win64.sha256`

首次构建会通过 pip 下载当前 Windows / Python 版本的依赖 wheel，并缓存到 `installer_build\wheelhouse\`；之后可加 `--skip-wheels` 复用缓存快速重打。

## 安装包做了什么

1. 解压内嵌的干净源码、Python 运行时（`runtime\python`）和离线依赖包（`wheelhouse`）。
2. 在安装目录离线创建 `.venv`，从 `wheelhouse` 安装 `requirements.txt` 与 `requirements-qq.txt`，无需联网。
3. 创建开始菜单/桌面快捷方式，启动 `Everstay.pyw`。
4. 已有安装目录的角色数据、记忆、聊天记录、`.env`、`NapCat/` 不会被覆盖或删除。

## 隐私边界

`build_installer.py` 打包前会审计并排除：

- 个人数据：`companion-ui/人格`、`记忆`、`他`、`聊天记录`、`桌面预览`、实例头像等
- 个人配置/运行态：`brain_config.json`、`world.json`、`instance_lexicon.json`、`proactive_state.json`、记忆/备份/日志等
- 凭据与登录态：任何 `.env`（保留 `.env.example`）、`official_openid_map.json`、`contacts.json`、`NapCat/`
- 源码目录中的 `.venv`、测试、构建缓存、UI 评审物料

## 静默安装（测试/批量部署）

```bat
Everstay-Setup-0.1.2-win64.exe --silent --dir "D:\Apps\Everstay" --no-shortcuts --no-launch
```

可选参数：`--shortcut-dir <dir>`、`--desktop-shortcut` / `--no-desktop-shortcut`、`--reinstall-venv`、`--launch`。
安装日志写到安装目录的 `install.log`。