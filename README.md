# PageForge

把文档拆成带顺序、标题、文本和提取方式的单元。PDF 按页，演示文稿按幻灯片，工作簿按工作表，DOCX 按正文，UTF-8 文本按换页符处理。OCR 为按需启用的本地 CPU 功能。

使用 Python 3.12，创建虚拟环境后运行 `python -m pip install -r requirements-dev.txt`、`python -m pytest -q` 检查格式解析和边界条件。可另装 requirements-ocr.txt。

设计起点是 [Docling Serve 的卡死任务讨论](https://github.com/docling-project/docling-serve/issues/759)。本项目独立实现文件解析和调度流程。
