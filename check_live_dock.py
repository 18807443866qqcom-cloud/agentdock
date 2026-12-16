from orchestrator import *
import subprocess, shutil
from threading import Thread
setup_path()
folder = ROOT / 'runs' / ('dock-check-' + datetime.now().strftime('%H%M%S'))
cfg = dict(load_config(ROOT), engine="ag2", max_calls=1)
cfg["routes"] = dict(cfg["routes"], feature_crud=["dsh"])
t = Thread(target=execute, args=(read(ROOT / "dock-check.json"), cfg, folder))
t.start()
seen = False
while t.is_alive():
    time.sleep(0.15)
    if (folder / 'dock.json').exists():
        data = read(folder / 'dock.json')
        pid = data['cards'].get('dsh', {}).get('pid')
        if pid and not seen:
            print("LIVE PID", pid, flush=True)
            seen = True
            write_json(folder / 'observed.json', data)
            subprocess.run([str(ROOT / 'AgentDock.exe'), '--check'], check=True, encoding="utf-8", errors="replace")
            shutil.copyfile(ROOT / 'AgentDock.png', ROOT / 'AgentDock-live.png')
t.join()
print(folder, read(folder / 'tasks.json')['summary'])
assert seen and read(folder / 'dock.json')['done'] == 1
