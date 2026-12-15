# Formal noise 本地验收

> 本报告对应历史 v1，不是当前代码的测试报告。数字、临时路径与 hash 均为历史记录，
> 未在本次文档整理中重新验收。当前选定机制见 [dynamic-noise-v3.md](dynamic-noise-v3.md)。

日期：2026-10-11。范围：直接修改 RoboTactile-next 正式源码，不部署、不启动实验，
不改写既有冻结 protocol/manifest、worker、checkpoint、cohort 或历史结果。

## 已完成

- 唯一动态 profile `mechanism_driven_v1`：F1/F2/F3/F5/A2/T1/T2/T3 动态机制，
  F6 因果加载/恢复与固定系数；A1/F4/F7/C1/C2 保持静态定义。
- 原公共 `materialize_noise_contract()` 编译 v3 正式合同；旧动态候选拒绝，
  不保留其 F4/F7/fullframe recovery 等不可达实现。历史静态合同不偷偷升级。
- 动态 F5 绑定 rest reference，修复反向运动方向锁死；新增左移、180 度反转性质测试。
- 逐帧 diagnostics → immutable finalization → episode archive → 独立 delivery
  检查与 sidecar hash/provenance 绑定。诊断不输入模型。
- 显式 N0 encoder binding、prefix/call/tensor-byte 限额、实际 forward 参数身份检查。
- 本地输入回放导出 Clean/delivered/difference、动态状态、source provenance 和滑块。

## 验证结果

| 检查 | 结果 |
|---|---|
| 源码完整 tests | 205 passed，0 skipped，0 failed |
| 非 editable wheel 安装，清除 PYTHONPATH 后完整 tests | 205 passed，0 skipped，0 failed |
| Ruff check（src/robotactile、tests） | passed |
| 本次 27 个 Python 文件 format check | passed |
| wheel/sdist 与源码 Python 文件逐字节一致 | 169 个文件全部一致 |
| Python 3.10 语法解析 | 169 个文件 passed；不是 3.10 运行时验收 |
| PyTorch toy encoder 真正 forward 采集 | passed：原 tensor、prefix、clone 拒绝、限额、missing event、调用次数 |
| Headless Chrome 回放页 | 4 个采样帧、每帧 6 张图全部加载；按钮/滑块通过；0 page errors |

浏览器使用 **synthetic F3 fixture**，并非云端实验截图。实测 tensor 测试使用 CPU toy model，
没有借此宣称 N0 真实 checkpoint、CUDA、Isaac 或服务器链路已验收。
`webapp-testing` 的离线浏览器检查确认页面行为；`daily-coding` 指导了先完整实现再集中回归。

## 可复现环境与工件

测试环境单独创建于 `/tmp/robotactile-formal-noise-tests.AfjsD0/venv`，没有修改仓库
原 `.venv` 或实验运行环境。Python 3.12；numpy 2.2.6、pytest 9.1.1、torch 2.14.1、
Pillow 12.3.0、ijson 3.5.1、Playwright 1.63.0。

源码测试命令：

```sh
PYTHONPATH=src /tmp/robotactile-formal-noise-tests.AfjsD0/venv/bin/python -m pytest -q tests
```

安装包测试从仓库外运行，使用该隔离环境中非 editable wheel，明确 `env -u PYTHONPATH`。
本次临时证据目录：`/tmp/robotactile-formal-noise-tests.AfjsD0`（系统清理临时目录后可能失效）。

| 工件 | SHA256 |
|---|---|
| source-tests.xml | `39ecd0001fa7934eb367d55f7c6e354e4234b8cbcc1a1994fce12bb219b0c53d` |
| wheel-tests.xml | `cb62e93a6a0d6b98f935d1d0e28472dd738f98f8eb7fc5d150ccf81df646c4e5` |
| dist/robotactile_next-0.1.0a3-py3-none-any.whl | `8666544705c9516c55bfb7efaf0f08501af89fe6872e47d5604d4394819e9dec` |
| dist/robotactile_next-0.1.0a3.tar.gz | `326a1cde6ada49dd26f61fdc8dbec4ae1083babb76ffa4bbd9e6eeffb8174d96` |

回放示例：`preview/index.html`；截图：`preview.png`；可重复的 UI 检查：`verify_preview.py`。

## 未作出的结论

未验证真实硬件参数分布、真实 N0 encoder 模块归属、CUDA 性能、native rollout 或 task SR。
未在 Python 3.10 解释器上运行测试。当前 numerical bounds 是明确版本化工程假设，
不是传感器标定值；base severity 不代表旧实验等效剂量。
新代码需要新冻结配置与独立实验 lineage，不能沿用旧结果或自动替换正在运行的部署。
