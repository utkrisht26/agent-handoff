from ..config import AgentId
from .antigravity import Antigravity
from .base import Adapter
from .claude import Claude
from .codex import Codex

ADAPTERS: dict[AgentId, Adapter] = {"claude": Claude(), "codex": Codex(), "antigravity": Antigravity()}
