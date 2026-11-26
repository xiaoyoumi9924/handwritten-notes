"""Measure complete web generation for every available handwriting preset.

Run from the project directory with PYTHONPATH=src. PNG hashes verify that
optimizations preserve the exported pages when compared with a previous run.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import statistics
import tempfile
import time
import zipfile

from markdown_to_handwrite.web import RenderService, _font_presets

SAMPLE = (
    '# 手写速度与质量\n\n'
    + ('这是用于测试所有字体生成速度的手写文稿，包含自然笔迹。'
       'English notes 123, repeated words and mathematics. ' * 4 + '\n\n') * 2
    + '公式：$x^2+2x+1=0$\n\n| 项目 | 数量 |\n|---|---|\n| 测试 | 123 |\n'
)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--repeat', type=int, default=3)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--compare', type=Path)
    args = parser.parse_args()
    if args.repeat < 1:
        parser.error('--repeat must be positive')
    previous = json.loads(args.compare.read_text()) if args.compare else {}
    results = {}
    for name, preset in _font_presets().items():
        config = {}
        for key, value in preset.items():
            section, field = key.split('.', 1)
            config.setdefault(section, {})[field] = value
        timings = []
        for _ in range(args.repeat):
            with tempfile.TemporaryDirectory(prefix='miaobi-benchmark-') as folder:
                start = time.perf_counter()
                response = RenderService(Path(folder)).render(SAMPLE, config)
                timings.append(time.perf_counter() - start)
                archive = Path(folder) / response['jobId'] / 'handwritten-pages.zip'
                with zipfile.ZipFile(archive) as pages:
                    hashes = [hashlib.sha256(pages.read(item)).hexdigest() for item in pages.namelist()]
        results[name] = {'seconds': statistics.median(timings), 'hashes': hashes,
                         'pages': response['pageCount']}
        print(f'{name}: {results[name]["seconds"]:.3f}s', flush=True)
        if name in previous:
            same = hashes == previous[name]['hashes']
            print(f'  identical page PNGs: {same}', flush=True)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding='utf-8')


if __name__ == '__main__':
    main()
