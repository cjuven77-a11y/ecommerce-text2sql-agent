from pathlib import Path

from pydantic import BaseModel, DirectoryPath


class PathsConfig(BaseModel):
    prompts_dir: DirectoryPath = Path("prompts")
    queries_dir: DirectoryPath = Path("queries")
    # 知识库根目录（global/ + datasets/<key>/manifest.yaml）；
    # 用普通 Path：目录缺失时匹配器优雅降级为"无业务知识"，不阻断启动
    knowledge_dir: Path = Path("knowledge_base")
