# bizflow-analyst

bizflow-analyst 是一个业务流自动生成工具。它读取业务方提供的制度、规范、流程文件和业务实例，借助大模型抽象出业务流程，生成结构化流程定义、流程文档、draw.io 流程图、图片流程图和待确认问题清单。之后可以通过对话式答复逐步修订，每次修订都会保留版本，并由同一份定义重新生成文档和流程图。

工具描述的是业务本身如何运转，不涉及审批系统的表单或线上流转配置。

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

| 环境变量 | 说明 |
|---|---|
| `BIZFLOW_API_KEY` | 必填，接口密钥。也接受 `OPENAI_API_KEY` |
| `BIZFLOW_MODEL` | 必填，模型名称 |
| `BIZFLOW_BASE_URL` | 接口地址，默认 `https://api.openai.com/v1` |
| `BIZFLOW_VISION_MODEL` | 识别图片和流程图页面使用的模型，默认与 `BIZFLOW_MODEL` 相同 |
| `BIZFLOW_VISION` | 设为 `0` 关闭图片识别 |
| `BIZFLOW_MAX_TOKENS` | 单次输出的最大 token 数 |
| `BIZFLOW_TIMEOUT` | 请求超时秒数，默认 300 |
| `BIZFLOW_FONT` | 图片流程图使用的中文字体文件路径 |

## 使用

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

### 2. 查看结果

输出目录中包含：

| 文件 | 内容 |
|---|---|
| `process-definition.json` | 结构化流程定义，其他文件都由它生成 |
| `process-doc.md` | 流程文档 |
| `flowchart.drawio` | 可在 draw.io 中编辑的流程图 |
| `flowchart.png` | 图片流程图 |
| `open-questions.md` | 待确认问题清单 |
| `validation-report.md` | 检验报告 |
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

每条答复会记录为一条人工确认（C01、C02……），修订后的结论引用对应编号。工具只修改答复涉及的内容，不会自行补全没有说明的部分。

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

流程图采用横向泳道：每个角色一条泳道，顶部是阶段栏，流程从左向右展开。活动框顶部显示编号，黄色文档形状表示交付件，绿色菱形表示判断，虚线框表示一组并行活动，虚线椭圆表示外部流程，红色连接符表示回退或跨度较大的跳转。连线颜色区分事实、人工确认、推断、缺失和冲突。

## 检验标准

`validation-report.md` 按以下七项给出检查结果：

1. **正确性**：用资料中的真实案例或推演路径回放流程。
2. **完整性**：检查流程目标、起终点、阶段、活动、输入输出、交付件、通过标准和角色职责。
3. **抽象性**：区分通用规则和只在特定条件下适用的特例要求。
4. **逻辑性**：检查引用、入口出口、判断分支、可达性和回路。
5. **可信性**：每条结论都要有文件名和位置，并标明事实、推断、缺失、冲突或人工确认。
6. **一致性**：核对流程图和文档中的活动、泳道、交付件、关系与流程定义一致。
7. **可验证性**：待确认问题附带出处和当前处理方式，便于业务方核对。

分析时如果发现错误，工具会请模型自动修正。待确认问题只保留影响流程骨架的内容，默认最多 5 个。

## 开发

```bash
pip install -e ".[dev]"
pytest
```

测试使用本地模拟的大模型接口，不需要真实密钥。
