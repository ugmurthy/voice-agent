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
    llm_provider: str = "openai"
    llm_key: str = ""
    model: str = "gpt-4.1-mini"
    ice_servers: list = field(default_factory=list)

    @classmethod
    def from_env(cls):
        import json

        load_dotenv()
        provider = os.getenv("VOICE_LLM_PROVIDER") or (
            "mesh" if os.getenv("MESH_API_KEY") else "openai"
        )
        if provider not in {"mesh", "openai"}:
            raise ValueError("VOICE_LLM_PROVIDER must be mesh or openai")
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
            llm_provider=provider,
            llm_key=os.getenv("MESH_API_KEY" if provider == "mesh" else "OPENAI_API_KEY", ""),
            model=os.getenv("VOICE_LLM_MODEL")
            or ("openai/gpt-4.1-mini" if provider == "mesh" else "gpt-4.1-mini"),
            ice_servers=json.loads(os.getenv("VOICE_ICE_SERVERS", "[]")),
        )
