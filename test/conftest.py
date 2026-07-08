import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "desire"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "diary_web"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "sensor_bridge"))
# ros_mcp は末尾に足す(server.py の名前が diary_web と重複するため、
# `import server` は diary_web 側、`import diary` は ros_mcp 側に解決させる)
sys.path.append(str(Path(__file__).resolve().parents[1] / "ros_mcp"))
sys.path.append(str(Path(__file__).resolve().parents[1] / "runner"))
