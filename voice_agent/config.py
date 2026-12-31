import os
import shlex
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv


@dataclass
class Config:
    mode: str = "bridge"
    data_dir: Path = Path(".data")
    workspace: Path = field(default_factory=Path.cwd)
    bridge_command: list[str] = field(default_factory=list)
    settings_path: str = ""
    profile_id: str = ""
    origin: str = "http://localhost:7860"
    token: str = ""
    deepgram_key: str = ""
    openai_key: str = ""
    model: str = "gpt-4.1-mini"
    ice_servers: list = field(default_factory=list)

    @classmethod
    def from_env(cls):
        import json

        load_dotenv()
        return cls(
            mode=os.getenv("VOICE_MODE", "bridge"),
            data_dir=Path(os.getenv("VOICE_DATA_DIR", ".data")).resolve(),
            workspace=Path(os.getenv("AGENT_WORKSPACE", ".")).resolve(),
            bridge_command=shlex.split(os.getenv("AGENT_BRIDGE_COMMAND", "")),
            settings_path=os.getenv("AGENT_SETTINGS_PATH", ""),
            profile_id=os.getenv("AGENT_PROFILE_ID", ""),
            origin=os.getenv("VOICE_ORIGIN", "http://localhost:7860").rstrip("/"),
            token=os.getenv("VOICE_ACCESS_TOKEN", ""),
            deepgram_key=os.getenv("DEEPGRAM_API_KEY", ""),
            openai_key=os.getenv("OPENAI_API_KEY", ""),
            model=os.getenv("VOICE_LLM_MODEL", "gpt-4.1-mini"),
            ice_servers=json.loads(os.getenv("VOICE_ICE_SERVERS", "[]")),
        )
