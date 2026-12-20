# Build from repository root: python -m PyInstaller packaging/windows.spec --noconfirm
from pathlib import Path
import tomllib

from PyInstaller.utils.hooks import collect_data_files, collect_submodules, copy_metadata
from PyInstaller.utils.win32.versioninfo import (
    FixedFileInfo, StringFileInfo, StringStruct, StringTable, VarFileInfo, VarStruct, VSVersionInfo,
)

root = Path(SPECPATH).parent
version = tomllib.loads((root / 'pyproject.toml').read_text(encoding='utf-8'))['project']['version']


def version_info(name):
    numbers = (*map(int, version.split('.')), 0)
    values = {
        'FileDescription': name,
        'FileVersion': version,
        'InternalName': name,
        'OriginalFilename': name + '.exe',
        'ProductName': 'RAGDB',
        'ProductVersion': version,
    }
    return VSVersionInfo(
        ffi=FixedFileInfo(filevers=numbers, prodvers=numbers),
        kids=[
            StringFileInfo([StringTable('040904B0', [StringStruct(k, v) for k, v in values.items()])]),
            VarFileInfo([VarStruct('Translation', [0x0409, 1200])]),
        ],
    )


datas = collect_data_files('ragdb')
hidden = collect_submodules('ragdb')
# Chroma and keyring instantiate these implementations by import path.
for package in ['chromadb', 'keyring.backends']:
    hidden += collect_submodules(package)
for package in ['chromadb', 'sentence_transformers', 'transformers', 'tokenizers', 'tiktoken']:
    datas += collect_data_files(package)
for package in ['chromadb', 'sentence-transformers', 'transformers', 'torch', 'tqdm', 'regex',
                'requests', 'packaging', 'filelock', 'numpy', 'tokenizers', 'huggingface-hub',
                'safetensors', 'pyyaml', 'scikit-learn', 'scipy']:
    datas += copy_metadata(package)
a = Analysis([str(root / 'packaging/launcher.py')], pathex=[str(root / 'src')],
             datas=datas, hiddenimports=hidden, excludes=['pytest', 'IPython', 'matplotlib', 'tkinter'],
             noarchive=False)
# Qt6 on Windows uses the OS ICU API (unversioned symbols). A foreign ICU
# found through PATH, e.g. Poppler's *_78 build, shadows it and breaks QtCore.
a.binaries = [entry for entry in a.binaries
              if Path(entry[0]).name.lower() not in {'icuuc.dll', 'icudt78.dll'}]
pyz = PYZ(a.pure)
cli = EXE(pyz, a.scripts, [], exclude_binaries=True, name='RAGDB-CLI', console=True,
          version=version_info('RAGDB-CLI'))
gui = EXE(pyz, a.scripts, [], exclude_binaries=True, name='RAGDB', console=False,
          version=version_info('RAGDB'))
coll = COLLECT(cli, gui, a.binaries, a.datas, name='RAGDB')
