# Recall 基线与 Qt 缩放验收（2026-11-25）

## 评估基线

使用内置 `ragdb-learning-v1` 数据集和 `--offline` 离线嵌入，在临时知识库中运行：

```powershell
uv run ragdb --config config.example.toml evaluate run .data/phase8-recall-baseline.json --offline
```

数据集 SHA256 为 `17eadffbdcf6318a6f59a138d1e8c08fdc6b2a95295ae8c251d2ee6bcbf5354e`，共 16 条查询。当前基线如下：

| K | Recall | MRR | nDCG |
| --- | ---: | ---: | ---: |
| 1 | 0.875000 | 1.000000 | 1.000000 |
| 3 | 0.968750 | 1.000000 | 0.989140 |
| 5 | 0.968750 | 1.000000 | 0.989140 |
| 10 | 1.000000 | 1.000000 | 0.994570 |

整体 `Recall@3=0.968750`，平均查询耗时 `80.850ms`，P95 `113.201ms`。逐题排名和阶段明细保存在[离线基线报告](2026-11-25-recall-baseline-offline.json)。该报告用于后续检索改动回归，不能代表用户自有语料的效果。

## Qt 缩放验收

新增独立进程测试，设置 `QT_QPA_PLATFORM=offscreen`、`QT_SCALE_FACTOR=1.5` 和 `QT_AUTO_SCREEN_SCALE_FACTOR=0`，以 768×768 窗口检查导航、详情栏和主内容宽度。验证结果为导航宽度 68、详情栏隐藏、主内容宽度至少 650，测试通过。

## 验收标准

1. 基线命令不修改用户资料库，并保存数据集摘要、逐题结果和阶段延迟。
2. 后续 Recall@K 变化可以通过相同数据集和配置复现。
3. 150% Qt 缩放下窄窗仍满足可操作布局约束。
