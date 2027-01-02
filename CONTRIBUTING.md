# 贡献指南

欢迎提出与 灵元造境 AI · Prompt Studio 相关的改进建议、可复现的问题和文档修正。

## 开发准备

Windows；Python 3.12/3.13；MySQL 8；已配置模型的 ComfyUI；可选 Groq API。

从仓库的默认分支创建工作分支，按 [README](README.md) 搭建开发环境。修改前先确认当前版本及相关功能。

## 测试

`python -m pytest tests/test_assistant.py -v`（离线助手测试）；系统、PWA 与优化测试使用独立 MySQL 测试库，参见 README。

提交时说明测试命令、结果、使用的环境和仍待验证的事项。

## 提交变更

1. 对照已有 Issue，明确改动的范围。
2. 使用清晰的提交说明，遵循现有代码风格，覆盖必要的回归场景。
3. 提交 PR，附复现步骤、验证结果，以及界面改动的脱敏截图（如适用）。

使用独立测试数据库，勿提交 .env、真实图片、提示词历史、数据库文件或 API Key。真实 ComfyUI/GPU 测试应记录软硬件环境。
