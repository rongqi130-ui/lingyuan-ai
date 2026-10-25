# 依赖锁定：从 requirements.txt 出发遍历依赖树，只记录应用依赖，不把开发机所有包都打包。
# 对比案例：pip freeze 适合干净的专用虚拟环境；共享环境中会混入无关包，因此这里按依赖关系收集。
"""Lock only application dependencies, excluding unrelated copied runtime packages."""
from importlib.metadata import distribution
# Path 用对象拼接和解析路径，避免手写不同系统的路径分隔符。
from pathlib import Path
from packaging.requirements import Requirement

root = Path(__file__).resolve().parents[1]
queue = [Requirement(line) for line in (root / 'requirements.txt').read_text().splitlines() if line.strip()]
seen, result = set(), {}
while queue:
    requirement = queue.pop()
    key = (requirement.name.lower(), tuple(sorted(requirement.extras)))
    if key in seen:
        continue
    seen.add(key)
    dist = distribution(requirement.name)
    result[dist.metadata['Name']] = dist.version
    for raw in dist.requires or []:
        child = Requirement(raw)
        if child.marker is None or any(child.marker.evaluate({'extra': extra}) for extra in (requirement.extras or {''})):
            queue.append(child)
# uvicorn's Windows-only helper is not needed by the Linux image.
lines = [f'{name}=={version}' + ('; sys_platform == "win32"' if name.lower() == 'colorama' else '') for name, version in sorted(result.items(), key=lambda entry: entry[0].lower())]
(root / 'requirements.lock.txt').write_text('\n'.join(lines) + '\n', encoding='utf-8')
print(f'Locked {len(lines)} application dependencies.')
