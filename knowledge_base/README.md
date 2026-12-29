# knowledge_base 知识库分层架构

> 按"全局通用层 + 数据集绑定层"组织。知识库与业务数据通过
> `manifest.yaml` 的 schema 指纹匹配，未匹配的数据源不会吃到任何业务知识。

## 目录结构

```
knowledge_base/
├── README.md                          ← 本文件：规范说明（不注入、不检索）
├── global/                            ← 全局层：无条件注入（与业务无关）
│   └── sql_dialect.yaml                  双引号/NULLIF/周口径/LIMIT 等通用规则
└── datasets/                          ← 数据集层：schema 指纹匹配后按数据集注入
    └── banyuan_delivery/              ← 拌客源外卖销售（当前唯一数据集）
        ├── manifest.yaml                 数据集清单：schema 指纹 + 知识文件登记
        ├── metrics/                      L1 口径层：匹配成功后注入 prompt
        │   ├── 01_核心指标口径.yaml         指标公式 + SQL模板 + 别名 + 陷阱
        │   └── 02_数据集档案.yaml           粒度 / 列语义 / 枚举 / 数据质量
        └── faq/                          L2 检索层：向量化后供 RAG 召回（暂未接入）
            ├── 01_数据质量FAQ.md
            ├── 02_指标计算FAQ.md
            └── 03_运营分析FAQ.md
```

## 匹配与注入规则（由 `app.knowledge` 匹配器实现）

1. chat 请求携带的 `tables_schema_xml`（或连接 introspect 结果）解析出**列名全集**
   ——表名是随机前缀，不作为匹配依据
2. 遍历 `datasets/*/manifest.yaml`，计算 `required_columns` 覆盖率，
   ≥ `min_coverage`（默认 0.8）判定命中；多命中取覆盖率高者
3. **命中** → 注入 `global + 该数据集 L1`；L2 检索（接入后）限定 `dataset_key`
4. **未命中** → 只注入 `global`，不注入任何业务知识，不报错
   ——这保证换新业务数据时不会吃到外卖口径

## 核心内容规范

1. **L1 不走检索**：算错即结论全错的知识（指标口径、粒度、枚举映射）
   匹配后必须完整注入，不依赖检索命中率
2. **L2 只放长尾**：漏检可接受的知识才进 FAQ；指标公式禁止只存在于 L2
3. **公式必须带 `formula_sql`**：SQL 模板的模型遵循率远高于自然语言
4. **别名必须穷举**：写进 `aliases`，保证任意措辞都能定位同一口径
5. **列映射显式化**：业务术语（"CPC推广费"）→ 真实列名（"cpc总费用"）
6. **global 零业务**：全局层禁止出现具体列名、指标、业务名词

## 新增业务数据集流程

1. `datasets/` 下新建 `<dataset_key>/manifest.yaml`（定义 schema 指纹）
2. 编写 `metrics/` L1 文件（先实测验证口径关系再写入）
3. 按需编写 `faq/` 长尾问答（一问一答 = 1 chunk，带 `[数据集][分类]` 路径头）
4. 用 `app.knowledge.matcher` 对新 schema XML 跑一次匹配验证

## 维护流程

1. 数据更新后重新验证 `verified_relations`，更新 `data_quality` 清单
2. 每个指标维护 ≥5 个 `eval_questions`，知识库变更后跑端到端回归

---
生成日期: 2026-09-14 | 现有数据集: banyuan_delivery（561 行, 2020-01~08）
