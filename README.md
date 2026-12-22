# Open BP Assistant

巅峰 BP 辅助小工具。纯视觉方案，不保证智力在线。

---

## 功能简介

- **桌面侧边栏**：独立小窗自动贴靠游戏右侧，支持 `📌` 置顶。
- **基础 / 进阶双建议**：同时给出禁用建议、选人建议与 5 人阵容参考。
- **盒子与人物偏好**：顶部切换「盒子偏好」，支持按阵容方向筛选、点头像选满 15 人，并给英雄打四档标签（`1. 偏好` / `2. 正常` / `3. 低练度` / `4. 绝不用(Ban)`）。
- **纯视觉识图与皮肤记忆**：一键截屏同步地图、先后手与当前手数；未识别皮肤右键选一次英雄即可自动记住本机模板。
- **可选自定义 API**：默认纯本地运行，也可按需填入兼容 OpenAI 格式的接口做辅助校准。

---

## 启动方式

### 1. 安装依赖（Python 3.11+）

```powershell
pip install pillow numpy pywebview
# 国内网络可选清华镜像：
# pip install -i https://pypi.tuna.tsinghua.edu.cn/simple pillow numpy pywebview
```

### 2. 运行

- **桌面侧边栏（推荐）**：双击 `启动开源BP助手.cmd`。
- **网页模式**：双击 `scripts\start_open_bp.cmd`（默认 `http://127.0.0.1:8790`）。
- **命令行方式**（无需 `pip install -e .`）：在仓库根目录执行 `set PYTHONPATH=src && python -m open_bp.cli desktop` 或 `serve --host 127.0.0.1 --port 8790`。

> 内置英雄头像位于 `assets/portraits/`，开箱即显示头像并支持截屏识图；用户在截屏后右键校准的皮肤模板会保存在本地 `user_data/cv_templates/`（已在 `.gitignore` 忽略），不会覆盖内置头像。

---

## 协议与免责

- **MIT License**。
- 本项目仅供个人学习、复盘与模拟练习，与游戏官方无关；使用第三方工具前请自行确认并遵守游戏《用户协议》，相关风险由使用者自行承担。
