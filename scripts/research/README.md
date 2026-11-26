# 研究与评估脚本

这里存放一次性的实验、评估和对比脚本（扫描滤镜、DocRes、手写擦除、矫正等），**不属于主程序运行路径**，也不在 CI 中执行。

- 均需在项目根目录运行，例如：`PYTHONPATH=src .venv/bin/python scripts/research/evaluate_scan_filters.py`
- 默认读写 `output/` 下的实验目录（已被 `.gitignore` 忽略）。
- 部分脚本依赖可选的 `torch`、`einops` 或本地模型权重，详见 `references/` 中对应的研究记录。

日常使用的工具脚本（清理输出、基准测试、字体/轨迹构建等）仍保留在上一级 `scripts/` 目录。
