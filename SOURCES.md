# 设计参考与范围

参考 [Docling Serve](https://github.com/docling-project/docling-serve) 对[卡住的任务](https://github.com/docling-project/docling-serve/issues/759)、[过载处理](https://github.com/docling-project/docling-serve/issues/581)和[进度反馈](https://github.com/docling-project/docling-serve/issues/754)的讨论。本仓库独立实现格式适配、排队协议、守护进程和工作台，未复制上游源码，与 Docling Serve 的 API 不兼容。

初版代码、测试及演示数据由 AI 辅助生成。实测范围和运行方法见 [README](README.md)。可选 OCR 使用 RapidOCR 的本地模型，运行依赖见 [requirements.txt](requirements.txt) 和 [requirements-ocr.txt](requirements-ocr.txt)。S3 测试使用本机 Moto 服务，无云端凭据和真实业务文件。
