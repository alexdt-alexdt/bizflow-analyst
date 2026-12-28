# bizflow-analyst

bizflow-analyst 是一个和人一起梳理业务的 AI 分析工具。它读取业务方提供的制度、规范、流程文件和业务实例，先和人讨论业务本质，再形成流程和阶段定义，生成流程图和流程文档。经过多轮优化定稿后，工具整理配套模板，输出可供电子流开发使用的完整资料包。

工具描述的是业务本身如何运转，电子流开发不在工具范围内。

## 安装

需要 Python 3.10 或更高版本。

```bash
git clone https://github.com/alexdt-alexdt/bizflow-analyst.git
cd bizflow-analyst
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -e .
```

## 配置大模型

工具调用兼容 OpenAI Chat Completions 接口的大模型服务，配置全部来自环境变量。请不要把密钥写进代码或提交到仓库。

```bash
export BIZFLOW_API_KEY=你的密钥
export BIZFLOW_BASE_URL=https://api.openai.com/v1
export BIZFLOW_MODEL=gpt-4o
```

也可以把 `.env.example` 复制为当前工作目录下的 `.env`。

### 使用 Gemini Neon

Gemini 提供兼容 OpenAI 的接口，按下面配置即可：

```bash
export BIZFLOW_API_KEY=你的Gemini密钥
export BIZFLOW_BASE_URL=https://generativelanguage.googleapis.com/v1beta/openai
export BIZFLOW_MODEL=gemini-4-neon
export BIZFLOW_TIMEOUT=900
```

Gemini Neon 需要 Gemini API 的付费层级，建议把超时调大。工具会按步骤自动选择思考强度：理解业务本质、生成流程定义、拆分子流程和整理模板使用 `medium`，图片识别、讨论、局部修改和改进建议使用 `low`。思考过程也占用输出额度，一般不要设置过小的 `BIZFLOW_MAX_TOKENS`。

| 环境变量 | 说明 |
|---|---|
| `BIZFLOW_API_KEY` | 必填，接口密钥。也接受 `OPENAI_API_KEY` |
| `BIZFLOW_MODEL` | 必填，模型名称 |
| `BIZFLOW_BASE_URL` | 接口地址，默认 `https://api.openai.com/v1` |
| `BIZFLOW_VISION_MODEL` | 识别图片和流程图页面使用的模型，默认与 `BIZFLOW_MODEL` 相同 |
| `BIZFLOW_VISION` | 设为 `0` 关闭图片识别 |
| `BIZFLOW_MAX_TOKENS` | 单次输出的最大 token 数 |
| `BIZFLOW_TIMEOUT` | 请求超时秒数，默认 300 |
| `BIZFLOW_CONTEXT_CHARS` | 每次调用送入的原文字符上限，默认 60000 |
| `BIZFLOW_REASONING_EFFORT` | 主要分析步骤的思考强度，例如 `low`、`medium`、`high`；设为 `off` 不发送该参数 |
| `BIZFLOW_FAST_MODEL` | 用于图片识别、讨论、局部修改、改进建议和意图判断的快速模型 |
| `BIZFLOW_STREAM` | 设为 `0` 关闭流式接收 |
| `BIZFLOW_CONCURRENCY` | 并行识别图片的数量，默认 4 |
| `BIZFLOW_FONT` | 图片流程图使用的中文字体文件路径 |

## 终端会话（推荐）

```bash
bizflow chat ./采购资料 -o ./out/采购
```

会话按以下顺序进行，每一步都由人确认：

1. **理解业务本质**：AI 讲清业务的目的、对象、参与方和关键决策，并主动提出疑问、缺失、冲突和改进建议。直接回复即可和 AI 讨论，理解一致后输入 `确认`。
2. **确认流程和阶段定义**：第一版写到阶段和主要活动，包括流程目标、起点和终点，各阶段的目标、主要活动及其关系、输出交付件、合格标准，以及角色和职责。
3. **确认流程图和流程文档**：生成流程图和嵌入流程图的 Markdown 流程文档。
4. **优化/更新**：展示完整的流程定义，AI 主动给出几条值得讨论的改进点。可以多轮修改流程、阶段和活动，拆细子活动或拆出子流程。完成后输入 `定稿`。
5. **确认配套模板**：根据定稿流程优化已有模板或新建模板，默认使用 Excel。
6. **交付**：生成 `delivery-package.zip` 和 `acceptance-report.md`。

### 会话中怎么回复

直接用自然语言回复即可：

| 回复示例 | 作用 |
|---|---|
| `确认`、`继续` | 认可当前内容，进入下一步 |
| `采纳 A01`、`不采纳 A02` | 回应 AI 提出的事项 |
| `把 S2 和 S3 合并`、`S1 的合格标准改为……` | 修改流程、阶段、角色或活动 |
| `把 040 拆细` | 回读原文，把该活动拆成子活动 |
| `把 040 拆成子流程` | 把该活动展开为独立子流程 |
| `建议` | 请 AI 对照资料提出改进建议 |
| `Q01: 由仓库确定` | 回答待确认问题 |
| `案例 三月订单: START,010,020,END` | 记录真实业务案例并回放 |
| `定稿` | 结束优化，开始整理配套模板 |
| `为什么这里需要财务审核？` | 询问依据，不修改内容 |
| `查看`、`帮助`、`退出` | 重新显示、查看用法、保存并离开 |

从流程定义开始，修改会先展示拟改内容。输入 `确认` 后才会写入，输入 `取消` 放弃，也可以继续说明如何调整。行尾加 `\` 可以输入多行，输入 `/file 说明.txt` 可以读取文件内容作为回复。

### 中断与继续

会话进度保存在输出目录的 `session.json` 中。中途退出、按 Ctrl-C 或模型调用失败后，再次运行同样的 `bizflow chat` 命令即可继续。

输出目录中已有流程结果时，`bizflow chat` 会先询问是沿用这份结果还是重新开始。直接从头开始可以加 `--restart`。

`session.json` 中保存了从资料中提取的原文，请像原始资料一样妥善保管。

## 直接分析

### 1. 分析资料

把同一个业务流的资料放进一个目录：

```bash
bizflow analyze ./采购资料 -o ./out/采购
```

支持的格式：

- PDF（`.pdf`）：提取文字，并把疑似流程图或扫描页渲染成图片交给视觉模型识别
- Word（`.docx`）、PPT（`.pptx`）、Excel（`.xlsx`、`.xlsm`、`.xls`）、CSV
- 图片（`.png`、`.jpg`、`.bmp`、`.gif`、`.webp`、`.tif`）
- Visio（`.vsdx`）：读取图形文字和连线关系
- 文本（`.txt`、`.md`）和 draw.io（`.drawio`）
- 旧版 `.doc`、`.ppt`、`.vsd` 需要本机安装 LibreOffice

一个目录默认对应一个业务流。如果模型认为应当拆分，会在文档中给出拆分建议。

常用参数：

- `--hint "只关注采购到验收这一段"`：给模型补充说明
- `--max-images 12`：最多识别的图片数量
- `--max-questions 5`：待确认问题的数量上限
- `--quick`：一次调用直接生成，跳过业务理解步骤

`analyze` 先理解业务本质，再生成流程和阶段定义，适合快速预览。

### 2. 查看结果

输出目录中包含：

| 文件 | 内容 |
|---|---|
| `process-definition.json` | 结构化流程定义，其他文件都由它生成 |
| `process-doc.md` | 流程文档，嵌入流程图，分析记录放在附录 |
| `flowchart.drawio` | 可在 draw.io 中编辑的流程图 |
| `flowchart.png` | 图片流程图 |
| `open-questions.md` | 待确认问题清单 |
| `validation-report.md` | 检验报告 |
| `acceptance-report.md` | 按交付验收标准汇总的检查结果 |
| `subprocesses/` | 子流程的定义、文档和流程图 |
| `templates/` | 配套模板 |
| `delivery-package.zip` | 交付资料包 |
| `versions/` | 每个版本的完整快照 |

### 3. 修订流程

```bash
# 交互式答复，可连续多轮
bizflow revise ./out/采购

# 直接传入答复
bizflow revise ./out/采购 -r "Q01: 由仓库确定验收标准" -r "Q02: 不需要财务复核"

# 从文件读取答复
bizflow revise ./out/采购 -f 答复.txt --author 张三
```

每条答复会记录为一条人工确认（C01、C02……），修订后的结论引用对应编号。工具只修改答复涉及的内容，不会自行补全没有说明的部分。原始资料目录仍然存在时，修订会同时参考原文。

### 4. 其他命令

```bash
bizflow check ./out/采购                     # 检查流程定义和图文一致性
bizflow replay ./out/采购                    # 回放已有案例
bizflow replay ./out/采购 --path START,010,020   # 用实际案例路径回放
bizflow history ./out/采购                   # 查看版本历史
bizflow restore ./out/采购 1                 # 把第 1 版恢复为新版本
bizflow render ./out/采购                    # 手动修改 JSON 后重新生成文档和流程图
```

## 流程图画法

流程图采用横向泳道：每个角色一条泳道，顶部是阶段栏，流程从左向右展开。活动框顶部显示编号，黄色文档形状表示交付件，绿色菱形表示判断，带标题栏的外框表示父活动，框内的圆角框表示子活动，虚线框表示一组并行活动，虚线椭圆表示外部流程，红色连接符表示回退或跨度较大的跳转。连线颜色区分事实、人工确认、推断、缺失和冲突。

## 检验标准

`validation-report.md` 按以下七项给出检查结果：

1. **正确性**：用资料中的真实案例或推演路径回放流程。
2. **完整性**：检查流程目标、起终点、阶段、活动、输入输出、交付件、通过标准和角色职责。
3. **抽象性**：区分通用规则和只在特定条件下适用的特例要求。
4. **逻辑性**：检查引用、入口出口、判断分支、可达性和回路。
5. **可信性**：每条结论都要有文件名和位置，并标明事实、推断、缺失、冲突或人工确认。
6. **一致性**：核对流程图和文档中的活动、泳道、交付件、关系与流程定义一致。
7. **可验证性**：待确认问题附带出处和当前处理方式，便于业务方核对。

`acceptance-report.md` 按最终交付的六条标准汇总：符合业务实际、要素完整、逻辑通顺、内容一致、模板可用、可交付开发。

分析时如果发现错误，工具会请模型自动修正。待确认问题只保留影响流程骨架的内容，默认最多 5 个。

## 开发

```bash
pip install -e ".[dev]"
pytest
```

测试使用本地模拟的大模型接口，不需要真实密钥。
