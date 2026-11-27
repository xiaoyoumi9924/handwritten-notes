"""Create a platform-specific application bundle with PyInstaller."""
from __future__ import annotations
import os
import plistlib
import shutil
import subprocess
import sys
from pathlib import Path

root = Path(__file__).resolve().parents[1]
os.chdir(root)
app_name = os.environ.get('MIAOBI_APP_NAME', 'Miaobi')
app_output = Path(os.environ.get('MIAOBI_DISTPATH', str(root / 'dist')))
args = [sys.executable, '-m', 'PyInstaller', '--noconfirm', '--clean', '--windowed',
        '--name', app_name, '--distpath', str(app_output), '--paths', 'src',
        *(['--icon', 'desktop/miaobi.ico'] if sys.platform == 'win32' else
          ['--icon', 'desktop/miaobi.icns'] if sys.platform == 'darwin' else []),
        '--collect-all', 'webview', '--collect-all', 'pillow_heif',
        '--add-data', 'src/markdown_to_handwrite/webui:markdown_to_handwrite/webui',
        '--add-data', 'src/markdown_to_handwrite/assets:markdown_to_handwrite/assets',
        '--add-data', 'background/提取的红线纸.png:background',
        '--add-data', 'background/提取的绿线纸.png:background',
        '--add-data', 'font/1_SDT.ttf:font',
        '--add-data', 'font/AnJingChenYingBiXingShu-2.ttf:font',
        '--add-data', 'font/PingFangShaoHuaTi-2.ttf:font',
        '--add-data', 'font/Latin-Caveat-Regular.ttf:font',
        '--add-data', 'font/Latin-Kalam-Regular.ttf:font',
        '--add-data', 'font/OFL-Caveat.txt:font',
        '--add-data', 'font/OFL-Kalam.txt:font',
        '--add-data', 'font_library/personal_v6:font_library/personal_v6',
        '--add-data', 'configs/personal_v6_test.json:configs', '--add-data', 'examples:examples',
        '--exclude-module', 'torch', '--exclude-module', 'tensorflow',
        'desktop/launcher.py']
subprocess.run(args, check=True)
if sys.platform == 'darwin':
    bundle = app_output / f'{app_name}.app'
    resources = bundle / 'Contents' / 'Resources'
    shutil.copy2(root / 'desktop' / 'miaobi.icns', resources / 'miaobi-final.icns')
    plist_path = bundle / 'Contents' / 'Info.plist'
    with plist_path.open('rb') as stream:
        info = plistlib.load(stream)
    info['CFBundleIconFile'] = 'miaobi-final.icns'
    with plist_path.open('wb') as stream:
        plistlib.dump(info, stream)
    subprocess.run(['codesign', '--force', '--deep', '--sign', '-', str(bundle)], check=True)
