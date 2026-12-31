# 本地资料与页码

旧索引的 8 份 PDF 按文件顺序计页，封面算第 1 页。P1 至 P6 各自从 1 开始。新版[来源清单](../../../../route_agent/knowledge/index/sources.json)另列译本、应用说明、论文、标准及工程记录，卡片同时保留物理页和已核实的印刷页。工程示例不作为项目验收标准。

| 代号 / 索引目录 | 书名及范围 | PDF 页数 |
| --- | --- | ---: |
| TL / tl | Eric Bogatin, *Practical Guide to Transmission Line Design and Characterization for Signal Integrity Applications* | 604 |
| DSO / scope | Eric Bogatin, *Practical Guide to Best Measurement Practices for Digital Oscilloscopes* | 523 |
| SI / si | Eric Bogatin，《信号完整性与电源完整性分析》第三版，中文本 | 521 |
| P1 / pdn1 | Larry D. Smith、Eric Bogatin，*Principles of Power Integrity for PDN Design* 第 1 章，PDN 设计 | 48 |
| P2 / pdn2 | 同书第 2 章，阻抗与电路模型 | 161 |
| P3 / pdn3 | 同书第 3 章，低阻抗测量 | 226 |
| P5 / pdn5 | 同书第 5 章，电容及安装 | 190 |
| P6 / pdn6 | 同书第 6 章，平面与电容 | 293 |

英文分册缺第 4、7 至 10 章。P5 第 20、22 页重复出现 §5.4 开头，第 25 到 26 页从式 5.8 跳到式 5.19。中文译本 `pdncn` 和英文分册共用作品 ID `pdn`。译本中已核对的页见[原页记录](../../../../route_agent/knowledge/index/readings.json)，不能据此补写英文缺页。第 5 章式 5-9 暂不用于计算。

旧索引共 2,566 页。三本带文字层的 PDF 有 1,636 页可提取文字，另有 3 张封面及 9 页空白或仅有页眉线。五份 PDN 分章文件共 918 页，逐页用英文 OCR，其中 P6 第 134 页只有图 6.18，图注在第 135 页。页数指处理范围。文字层和 OCR 都会错读根号、小数点、上下标、希腊字母和量纲。核对新增公式时看原页及相邻页，检查变量定义与单位。

## 仅在需要定位或重建时使用

新资料按[知识库维护说明](../../../../docs/knowledge-ingestion.md)生成私有清册，查看未读区间、缺页与复审状态。下面的命令仅用于重建旧索引。

在 PCBRouteAgent 仓库根目录运行。需要本地 Poppler 的 pdftotext、pdftoppm，独立 Python 3.12 环境中的 tesserocr 和 Pillow，以及含 eng.traineddata 的本地目录。工具按 SHA-256 校验版本，缺失或版本不符时先核对资料。重建会覆盖本地逐页文本与索引。

```sh
python scripts/lceda_layout_sources.py "$BOOK_DIR" --tessdata "$TESSDATA_DIR"
rg -i 'shunt|two.port' runs/lceda/books/pdn3
pdftoppm -f 110 -singlefile -r 144 -png "$PDN3_PDF" runs/lceda/books/check
```

`$BOOK_DIR` 指向这 8 份本地 PDF，`$PDN3_PDF` 指向其中的 P3 文件。脚本最多使用两个 OCR 进程。`runs/lceda/books/index.json` 记录来源摘要、页码、提取方式、字符数和 OCR 置信度。例如 P3 第 110 页对应 `pdn3/0110.txt`。意外空页标记为 review，需看原图。保留私有资料在本地，原书、OCR、索引和截图都不进入版本库或远程服务。
