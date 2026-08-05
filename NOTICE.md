# NOTICE - DeskPilot 第三方与模型权重声明

DeskPilot 本体以 Apache License 2.0 分发（见 LICENSE）。
本项目运行时依赖的第三方库及其许可证兼容性（详见 docs/07 §9）：

| 组件 | 许可证 | 兼容性 |
|------|--------|--------|
| uiautomation | Apache-2.0 | ✅ |
| comtypes | MIT | ✅ |
| pywin32 | PSF | ✅ |
| mss | MIT | ✅ |
| Pillow | HPND (MIT-style) | ✅ |
| pyautogui | BSD-3-Clause | ✅ |
| httpx | BSD-3-Clause | ✅ |
| pydantic / pydantic-settings | MIT | ✅ |
| openai | Apache-2.0 | ✅ |
| typer | MIT | ✅ |
| rich | MIT | ✅ |
| langgraph（可选组） | MIT | ✅ |
| mcp（可选组） | MIT | ✅ |

## 模型权重声明（重要）

OmniParser V2（microsoft/OmniParser-v2.0）为**独立 sidecar 环境**组件，
不随本项目分发、不入库：

- OmniParser 代码：MIT ✅
- **icon_detect 权重：AGPL-3.0 ⚠️**
  - 该权重由用户自行通过 `huggingface-cli download microsoft/OmniParser-v2.0`
    独立下载（见 docs/07 §6.2），不与 DeskPilot 主程序打包分发
  - AGPL-3.0 权重仅以独立进程（HTTP sidecar，端口 8933）提供服务，
    DeskPilot 主程序通过 HTTP 调用，不构成衍生作品
  - 若您的使用场景不允许 AGPL 组件，请保持 `DESKPILOT_OMNI_ENABLED=false`
    （默认关闭），DeskPilot 将以 L0/L1 纯 UIA 链路运行，功能不受核心影响

## 评测与演示素材

DeskPilot-Bench Mini 任务定义（deskpilot/eval/bench_mini.py）为原创内容，
随本项目 Apache-2.0 分发。
