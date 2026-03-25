# -*- coding: utf-8 -*-
"""
本地 Alias 沙箱 - 直接在主机环境执行，但保持 call_tool() API 兼容

无需 Docker/K8s，适合 Windows 等无法安装容器的环境
"""

import os
import subprocess
import io
import json
import asyncio
from pathlib import Path
from typing import Optional, Any, Dict, Union, Tuple
from contextlib import redirect_stdout, redirect_stderr
from concurrent.futures import ThreadPoolExecutor

from loguru import logger

# 导入 AgentScope Runtime 基类
from agentscope_runtime.sandbox.box.sandbox import Sandbox, SandboxBase
from agentscope_runtime.sandbox.enums import SandboxType

# 动态添加 alias 类型（如果不存在）
if "ALIAS" not in SandboxType.__members__:
    SandboxType.add_member("ALIAS", "alias")


class LocalAliasSandbox(SandboxBase):
    """
    本地 Alias 沙箱实现
    
    直接在主机环境执行代码和命令，但保持与容器沙箱完全兼容的 API 接口。
    适用于无法使用 Docker 的环境（如 Windows 某些场景）。
    
    使用示例:
        ```python
        # 同步模式
        with LocalAliasSandbox(workspace_dir="/tmp/alias_workspace") as sandbox:
            result = sandbox.call_tool("run_ipython_cell", {"code": "print('Hello')"})
            print(result)
        
        # 异步模式
        async with LocalAliasSandbox(workspace_dir="/tmp/alias_workspace") as sandbox:
            result = await sandbox.call_tool_async("run_ipython_cell", {"code": "print('Hello')"})
            print(result)
        ```
    """
    
    # 安全配置
    ALLOWED_SHELL_COMMANDS = {
        # Python 相关
        "python", "python3", "pip", "pip3",
        # 文件操作
        "ls", "dir", "cat", "cp", "mv", "rm", "mkdir", "touch", "chmod",
        "find", "grep", "head", "tail", "wc",
        # 压缩
        "tar", "zip", "unzip", "gzip",
        # 网络
        "wget", "curl",
        # 版本控制
        "git",
        # 系统信息
        "pwd", "whoami", "uname", "echo", "env",
        # 文本处理
        "sed", "awk", "sort", "uniq",
    }
    
    DANGEROUS_PATTERNS = [
        "rm -rf /",
        "rm -rf /*",
        "dd if=/dev/zero",
        ":(){:|:&};:",
        "chmod 777 /",
        "mkfs",
        "fdisk",
        "sudo",
        "su -",
        "> /dev/sda",
    ]
    
    def __init__(
        self,
        sandbox_id: Optional[str] = None,
        timeout: int = 3000,
        base_url: Optional[str] = None,
        bearer_token: Optional[str] = None,
        sandbox_type: SandboxType = "alias",
        workspace_dir: str = "/tmp/alias_workspace",
        enable_security: bool = True,
    ):
        """
        初始化本地沙箱
        
        Args:
            sandbox_id: 沙箱 ID（可选，自动生成）
            timeout: 超时时间（毫秒）
            base_url: 基础 URL（本地模式不使用）
            bearer_token: 认证令牌（本地模式不使用）
            sandbox_type: 沙箱类型
            workspace_dir: 工作目录路径（相当于容器的 /workspace）
            enable_security: 是否启用安全检查
        """
        # 调用父类初始化
        super().__init__(
            sandbox_id=sandbox_id,
            timeout=timeout,
            base_url=base_url,
            bearer_token=bearer_token,
            sandbox_type=sandbox_type,
        )
        
        # 设置工作目录
        self.workspace_dir = Path(workspace_dir).resolve()
        self.workspace_dir.mkdir(parents=True, exist_ok=True)
        
        # 如果没有 sandbox_id，生成一个
        if not self._sandbox_id:
            self._sandbox_id = f"local-{os.getpid()}-{id(self)}"
        
        # 安全配置
        self.enable_security = enable_security
        
        # 线程池用于异步操作
        self._executor = ThreadPoolExecutor(max_workers=4)
        
        logger.info(f"[LocalAliasSandbox] 初始化完成，工作目录：{self.workspace_dir}")
    
    def __enter__(self):
        """上下文管理器入口"""
        logger.debug(f"[LocalAliasSandbox] 进入上下文：{self.sandbox_id}")
        return self
    
    def __exit__(self, exc_type, exc_value, traceback):
        """上下文管理器出口"""
        logger.debug(f"[LocalAliasSandbox] 退出上下文：{self.sandbox_id}")
        self._cleanup()
        self._executor.shutdown(wait=True)
    
    async def __aenter__(self):
        """异步上下文管理器入口"""
        logger.debug(f"[LocalAliasSandbox] 进入异步上下文：{self.sandbox_id}")
        return self
    
    async def __aexit__(self, exc_type, exc_value, traceback):
        """异步上下文管理器出口"""
        logger.debug(f"[LocalAliasSandbox] 退出异步上下文：{self.sandbox_id}")
        await self._cleanup_async()
        self._executor.shutdown(wait=True)
    
    # ========== 核心 API: call_tool ==========
    
    def call_tool(
        self,
        name: str,
        arguments: Optional[Dict[str, Any]] = None,
    ) -> Any:
        """
        执行工具调用（同步版本）
        
        Args:
            name: 工具名称
            arguments: 工具参数
            
        Returns:
            执行结果（格式与远程沙箱相同）
        """
        if arguments is None:
            arguments = {}
        
        logger.debug(f"[LocalSandbox] call_tool: {name}, args: {arguments}")
        
        # 根据工具名分发到本地实现
        tool_handlers = {
            "run_ipython_cell": lambda: self._local_run_ipython(arguments.get("code", "")),
            "run_shell_command": lambda: self._local_run_shell(arguments.get("command", "")),
            "read_file": lambda: self._local_read_file(arguments.get("path", "")),
            "write_file": lambda: self._local_write_file(
                arguments.get("path", ""),
                arguments.get("content", ""),
            ),
            "list_directory": lambda: self._local_list_directory(arguments.get("path", "/workspace")),
            "directory_tree": lambda: self._local_directory_tree(arguments.get("path", "/workspace")),
            "create_directory": lambda: self._local_create_directory(arguments.get("path", "")),
            "delete_file": lambda: self._local_delete_file(arguments.get("path", "")),
            "delete_directory": lambda: self._local_delete_directory(arguments.get("path", "")),
            "copy_file": lambda: self._local_copy_file(
                arguments.get("source", ""),
                arguments.get("destination", ""),
            ),
            "move_file": lambda: self._local_move_file(
                arguments.get("source", ""),
                arguments.get("destination", ""),
            ),
            "edit_file": lambda: self._local_edit_file(
                arguments.get("path", ""),
                arguments.get("old_text", ""),
                arguments.get("new_text", ""),
            ),
            "list_allowed_directories": lambda: self._local_list_allowed_directories(),
            "search_files": lambda: self._local_search_files(
                arguments.get("path", "/workspace"),
                arguments.get("pattern", "*"),
            ),
        }
        
        handler = tool_handlers.get(name)
        if handler:
            try:
                return handler()
            except Exception as e:
                logger.error(f"[LocalSandbox] 工具执行失败 {name}: {e}")
                return {
                    "content": [
                        {
                            "type": "text",
                            "text": f"Error executing {name}: {str(e)}",
                            "description": "error",
                        }
                    ],
                    "isError": True,
                }
        else:
            return {
                "content": [
                    {
                        "type": "text",
                        "text": f"Unknown tool: {name}",
                        "description": "error",
                    }
                ],
                "isError": True,
            }
    
    async def call_tool_async(
        self,
        name: str,
        arguments: Optional[Dict[str, Any]] = None,
    ) -> Any:
        """
        执行工具调用（异步版本）
        
        Args:
            name: 工具名称
            arguments: 工具参数
            
        Returns:
            执行结果（格式与远程沙箱相同）
        """
        if arguments is None:
            arguments = {}
        
        logger.debug(f"[LocalSandbox] call_tool_async: {name}, args: {arguments}")
        
        # 在线程池中执行同步方法
        loop = asyncio.get_event_loop()
        return await loop.run_in_executor(
            self._executor,
            lambda: self.call_tool(name, arguments),
        )
    
    # ========== Python 执行 ==========
    
    def _local_run_ipython(self, code: str) -> Dict:
        """
        本地执行 Python 代码
        
        Args:
            code: Python 代码字符串
            
        Returns:
            执行结果（stdout/stderr）
        """
        stdout_buf = io.StringIO()
        stderr_buf = io.StringIO()
        
        try:
            old_cwd = os.getcwd()
            os.chdir(self.workspace_dir)
            
            with redirect_stdout(stdout_buf), redirect_stderr(stderr_buf):
                # 使用 exec 执行代码，提供安全的命名空间
                exec_globals = {
                    "__builtins__": __builtins__,
                    "__file__": "<sandbox>",
                }
                exec(code, exec_globals)
            
            os.chdir(old_cwd)
        except Exception as e:
            os.chdir(old_cwd)
            stderr_buf.write(f"Execution error: {str(e)}\n")
            logger.error(f"[LocalSandbox] Python 执行错误：{e}")
        
        # 构造与沙箱服务器相同的返回格式
        content_list = [
            {
                "type": "text",
                "text": stdout_buf.getvalue(),
                "description": "stdout",
            }
        ]
        
        stderr_content = stderr_buf.getvalue()
        if stderr_content:
            content_list.append(
                {
                    "type": "text",
                    "text": stderr_content,
                    "description": "stderr",
                }
            )
        
        return {
            "content": content_list,
            "isError": bool(stderr_content),
        }
    
    # ========== Shell 命令执行 ==========
    
    def _local_run_shell(self, command: str) -> Dict:
        """
        本地执行 Shell 命令
        
        Args:
            command: Shell 命令字符串
            
        Returns:
            执行结果（stdout/stderr/returncode）
        """
        # 安全检查
        if self.enable_security:
            security_check = self._check_command_security(command)
            if not security_check["allowed"]:
                return {
                    "content": [
                        {
                            "type": "text",
                            "text": f"Command blocked for security: {security_check['reason']}",
                            "description": "error",
                        }
                    ],
                    "isError": True,
                }
        
        try:
            result = subprocess.run(
                command,
                shell=True,
                cwd=self.workspace_dir,
                capture_output=True,
                text=True,
                timeout=300,  # 5 分钟超时
            )
            
            content_list = [
                {
                    "type": "text",
                    "text": result.stdout,
                    "description": "stdout",
                }
            ]
            
            if result.stderr:
                content_list.append(
                    {
                        "type": "text",
                        "text": result.stderr,
                        "description": "stderr",
                    }
                )
            
            content_list.append(
                {
                    "type": "text",
                    "text": str(result.returncode),
                    "description": "returncode",
                }
            )
            
            return {
                "content": content_list,
                "isError": result.returncode != 0 or bool(result.stderr),
            }
            
        except subprocess.TimeoutExpired:
            return {
                "content": [
                    {
                        "type": "text",
                        "text": "Command timed out after 300 seconds",
                        "description": "error",
                    }
                ],
                "isError": True,
            }
        except Exception as e:
            return {
                "content": [
                    {
                        "type": "text",
                        "text": str(e),
                        "description": "error",
                    }
                ],
                "isError": True,
            }
    
    def _check_command_security(self, command: str) -> Dict:
        """
        检查命令安全性
        
        Args:
            command: 要检查的命令
            
        Returns:
            {"allowed": bool, "reason": str}
        """
        # 检查危险模式
        for pattern in self.DANGEROUS_PATTERNS:
            if pattern in command:
                return {
                    "allowed": False,
                    "reason": f"Dangerous pattern detected: {pattern}",
                }
        
        # 检查命令白名单（只检查第一个命令）
        base_cmd = command.split()[0] if command.split() else ""
        base_cmd = os.path.basename(base_cmd)
        
        if base_cmd and base_cmd not in self.ALLOWED_SHELL_COMMANDS:
            return {
                "allowed": False,
                "reason": f"Command not in whitelist: {base_cmd}",
            }
        
        return {"allowed": True, "reason": ""}
    
    # ========== 文件操作 ==========
    
    def _local_read_file(self, path: str) -> Dict:
        """
        本地读取文件
        
        Args:
            path: 文件路径（相对于 /workspace）
            
        Returns:
            文件内容
        """
        try:
            full_path = self._resolve_workspace_path(path)
            
            if not full_path.exists():
                return {
                    "content": [
                        {"type": "text", "text": f"File not found: {path}"}
                    ],
                    "isError": True,
                }
            
            if not full_path.is_file():
                return {
                    "content": [
                        {"type": "text", "text": f"Not a file: {path}"}
                    ],
                    "isError": True,
                }
            
            # 尝试 UTF-8 读取，失败则返回二进制
            try:
                content = full_path.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                content = full_path.read_bytes().hex()
                content = f"[Binary file, hex encoded]: {content}"
            
            return {
                "content": [
                    {"type": "text", "text": content, "description": "content"}
                ],
                "isError": False,
            }
        except Exception as e:
            return {
                "content": [{"type": "text", "text": str(e)}],
                "isError": True,
            }
    
    def _local_write_file(self, path: str, content: str) -> Dict:
        """
        本地写入文件
        
        Args:
            path: 文件路径
            content: 文件内容
            
        Returns:
            操作结果
        """
        try:
            full_path = self._resolve_workspace_path(path)
            full_path.parent.mkdir(parents=True, exist_ok=True)
            full_path.write_text(content, encoding="utf-8")
            
            return {
                "content": [
                    {"type": "text", "text": f"File written: {path}"}
                ],
                "isError": False,
            }
        except Exception as e:
            return {
                "content": [{"type": "text", "text": str(e)}],
                "isError": True,
            }
    
    def _local_list_directory(self, path: str) -> Dict:
        """
        本地列出目录
        
        Args:
            path: 目录路径
            
        Returns:
            目录内容列表
        """
        try:
            full_path = self._resolve_workspace_path(path)
            
            if not full_path.exists():
                return {
                    "content": [
                        {"type": "text", "text": f"Directory not found: {path}"}
                    ],
                    "isError": True,
                }
            
            if not full_path.is_dir():
                return {
                    "content": [
                        {"type": "text", "text": f"Not a directory: {path}"}
                    ],
                    "isError": True,
                }
            
            lines = []
            for item in sorted(full_path.iterdir()):
                prefix = "[DIR] " if item.is_dir() else "[FILE] "
                lines.append(f"{prefix}{item.name}")
            
            return {
                "content": [
                    {"type": "text", "text": "\n".join(lines)}
                ],
                "isError": False,
            }
        except Exception as e:
            return {
                "content": [{"type": "text", "text": str(e)}],
                "isError": True,
            }
    
    def _local_directory_tree(self, path: str) -> Dict:
        """
        本地获取目录树
        
        Args:
            path: 目录路径
            
        Returns:
            目录树结构（JSON）
        """
        try:
            full_path = self._resolve_workspace_path(path)
            
            def build_tree(dir_path: Path) -> list:
                result = []
                try:
                    for item in sorted(dir_path.iterdir()):
                        if item.is_dir():
                            result.append({
                                "name": item.name,
                                "type": "directory",
                                "children": build_tree(item),
                            })
                        else:
                            result.append({
                                "name": item.name,
                                "type": "file",
                            })
                except PermissionError:
                    pass
                return result
            
            tree = build_tree(full_path)
            return {
                "content": [
                    {"type": "text", "text": json.dumps(tree, indent=2)}
                ],
                "isError": False,
            }
        except Exception as e:
            return {
                "content": [{"type": "text", "text": str(e)}],
                "isError": True,
            }
    
    def _local_create_directory(self, path: str) -> Dict:
        """
        本地创建目录
        
        Args:
            path: 目录路径
            
        Returns:
            操作结果
        """
        try:
            full_path = self._resolve_workspace_path(path)
            full_path.mkdir(parents=True, exist_ok=True)
            return {
                "content": [
                    {"type": "text", "text": f"Directory created: {path}"}
                ],
                "isError": False,
            }
        except Exception as e:
            return {
                "content": [{"type": "text", "text": str(e)}],
                "isError": True,
            }
    
    def _local_delete_file(self, path: str) -> Dict:
        """
        本地删除文件
        
        Args:
            path: 文件路径
            
        Returns:
            操作结果
        """
        try:
            full_path = self._resolve_workspace_path(path)
            
            if not full_path.exists():
                return {
                    "content": [
                        {"type": "text", "text": f"File not found: {path}"}
                    ],
                    "isError": True,
                }
            
            if not full_path.is_file():
                return {
                    "content": [
                        {"type": "text", "text": f"Not a file: {path}"}
                    ],
                    "isError": True,
                }
            
            full_path.unlink()
            return {
                "content": [
                    {"type": "text", "text": f"File deleted: {path}"}
                ],
                "isError": False,
            }
        except Exception as e:
            return {
                "content": [{"type": "text", "text": str(e)}],
                "isError": True,
            }
    
    def _local_delete_directory(self, path: str) -> Dict:
        """
        本地删除目录
        
        Args:
            path: 目录路径
            
        Returns:
            操作结果
        """
        import shutil
        
        try:
            full_path = self._resolve_workspace_path(path)
            
            if not full_path.exists():
                return {
                    "content": [
                        {"type": "text", "text": f"Directory not found: {path}"}
                    ],
                    "isError": True,
                }
            
            if not full_path.is_dir():
                return {
                    "content": [
                        {"type": "text", "text": f"Not a directory: {path}"}
                    ],
                    "isError": True,
                }
            
            shutil.rmtree(full_path)
            return {
                "content": [
                    {"type": "text", "text": f"Directory deleted: {path}"}
                ],
                "isError": False,
            }
        except Exception as e:
            return {
                "content": [{"type": "text", "text": str(e)}],
                "isError": True,
            }
    
    def _local_search_files(self, path: str, pattern: str) -> Dict:
        """
        本地搜索文件
        
        Args:
            path: 搜索的目录路径
            pattern: 搜索模式（支持通配符）
            
        Returns:
            匹配的文件列表
        """
        try:
            full_path = self._resolve_workspace_path(path)
            
            if not full_path.exists():
                return {
                    "content": [
                        {"type": "text", "text": f"Directory not found: {path}"}
                    ],
                    "isError": True,
                }
            
            if not full_path.is_dir():
                return {
                    "content": [
                        {"type": "text", "text": f"Not a directory: {path}"}
                    ],
                    "isError": True,
                }
            
            # 使用 glob 搜索文件
            import glob
            search_pattern = str(full_path / pattern)
            matches = glob.glob(search_pattern, recursive=True)
            
            # 转换为相对路径
            relative_matches = [str(Path(m).relative_to(full_path)) for m in matches]
            
            return {
                "content": [
                    {"type": "text", "text": "\n".join(relative_matches) if relative_matches else "No files found"}
                ],
                "isError": False,
            }
        except Exception as e:
            return {
                "content": [{"type": "text", "text": str(e)}],
                "isError": True,
            }
    
    def _local_list_allowed_directories(self) -> Dict:
        """
        列出允许访问的目录（本地沙箱只有工作目录）
        
        Returns:
            允许访问的目录列表
        """
        return {
            "content": [
                {"type": "text", "text": f"Allowed directories:\n- {self.workspace_dir}"}
            ],
            "isError": False,
        }
    
    def _local_edit_file(self, path: str, old_text: str, new_text: str) -> Dict:
        """
        本地编辑文件（查找替换）
        
        Args:
            path: 文件路径
            old_text: 要替换的原文本
            new_text: 替换后的新文本
            
        Returns:
            操作结果
        """
        try:
            full_path = self._resolve_workspace_path(path)
            
            if not full_path.exists():
                return {
                    "content": [
                        {"type": "text", "text": f"File not found: {path}"}
                    ],
                    "isError": True,
                }
            
            if not full_path.is_file():
                return {
                    "content": [
                        {"type": "text", "text": f"Not a file: {path}"}
                    ],
                    "isError": True,
                }
            
            # 读取文件内容
            content = full_path.read_text(encoding="utf-8")
            
            # 检查 old_text 是否存在
            if old_text not in content:
                return {
                    "content": [
                        {"type": "text", "text": f"old_text not found in file: {path}"}
                    ],
                    "isError": True,
                }
            
            # 执行替换
            new_content = content.replace(old_text, new_text, 1)  # 只替换第一次出现
            full_path.write_text(new_content, encoding="utf-8")
            
            return {
                "content": [
                    {"type": "text", "text": f"File edited successfully: {path}"}
                ],
                "isError": False,
            }
        except Exception as e:
            return {
                "content": [{"type": "text", "text": str(e)}],
                "isError": True,
            }
    
    def _local_copy_file(self, source: str, destination: str) -> Dict:
        """
        本地复制文件
        
        Args:
            source: 源路径
            destination: 目标路径
            
        Returns:
            操作结果
        """
        import shutil
        
        try:
            src_path = self._resolve_workspace_path(source)
            dst_path = self._resolve_workspace_path(destination)
            
            if not src_path.exists():
                return {
                    "content": [
                        {"type": "text", "text": f"Source not found: {source}"}
                    ],
                    "isError": True,
                }
            
            dst_path.parent.mkdir(parents=True, exist_ok=True)
            
            if src_path.is_dir():
                shutil.copytree(src_path, dst_path)
            else:
                shutil.copy2(src_path, dst_path)
            
            return {
                "content": [
                    {"type": "text", "text": f"Copied: {source} -> {destination}"}
                ],
                "isError": False,
            }
        except Exception as e:
            return {
                "content": [{"type": "text", "text": str(e)}],
                "isError": True,
            }
    
    def _local_move_file(self, source: str, destination: str) -> Dict:
        """
        本地移动文件
        
        Args:
            source: 源路径
            destination: 目标路径
            
        Returns:
            操作结果
        """
        import shutil
        
        try:
            src_path = self._resolve_workspace_path(source)
            dst_path = self._resolve_workspace_path(destination)
            
            if not src_path.exists():
                return {
                    "content": [
                        {"type": "text", "text": f"Source not found: {source}"}
                    ],
                    "isError": True,
                }
            
            dst_path.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(src_path), str(dst_path))
            
            return {
                "content": [
                    {"type": "text", "text": f"Moved: {source} -> {destination}"}
                ],
                "isError": False,
            }
        except Exception as e:
            return {
                "content": [{"type": "text", "text": str(e)}],
                "isError": True,
            }
    
    # ========== AliasSandbox 特有方法 ==========
    
    def download_file(
        self,
        file_path: str,
    ) -> Optional[Union[Tuple[bytes, str], Dict]]:
        """
        下载文件（兼容 AliasSandbox 的 download_file）
        
        Args:
            file_path: 文件路径（相对于 /workspace）
            
        Returns:
            (content, mime_type) 或 Dict（错误时）
        """
        try:
            full_path = self._resolve_workspace_path(file_path)
            
            if not full_path.exists() or not full_path.is_file():
                return {
                    "error": f"File not found: {file_path}",
                    "isError": True,
                }
            
            content = full_path.read_bytes()
            
            # 简单的 MIME 类型检测
            mime_type = self._guess_mime_type(full_path)
            
            return content, mime_type
            
        except Exception as e:
            logger.error(f"[LocalSandbox] 下载文件失败：{e}")
            return {
                "error": str(e),
                "isError": True,
            }
    
    def upload_file(self, file_path: str, content: bytes) -> bool:
        """
        上传文件（兼容 AliasSandbox 的 upload_file）
        
        Args:
            file_path: 文件路径（相对于 /workspace）
            content: 文件内容（字节）
            
        Returns:
            True 成功，False 失败
        """
        try:
            full_path = self._resolve_workspace_path(file_path)
            full_path.parent.mkdir(parents=True, exist_ok=True)
            full_path.write_bytes(content)
            logger.info(f"[LocalSandbox] 文件上传成功：{file_path}")
            return True
        except Exception as e:
            logger.error(f"[LocalSandbox] 文件上传失败：{e}")
            return False
    
    def _guess_mime_type(self, path: Path) -> str:
        """简单的 MIME 类型猜测"""
        suffix = path.suffix.lower()
        mime_map = {
            ".txt": "text/plain",
            ".md": "text/markdown",
            ".py": "text/x-python",
            ".js": "application/javascript",
            ".json": "application/json",
            ".html": "text/html",
            ".css": "text/css",
            ".csv": "text/csv",
            ".xml": "application/xml",
            ".yaml": "application/x-yaml",
            ".yml": "application/x-yaml",
            ".png": "image/png",
            ".jpg": "image/jpeg",
            ".jpeg": "image/jpeg",
            ".gif": "image/gif",
            ".pdf": "application/pdf",
            ".zip": "application/zip",
            ".tar": "application/x-tar",
            ".gz": "application/gzip",
        }
        return mime_map.get(suffix, "application/octet-stream")
    
    # ========== 辅助方法 ==========
    
    def _cleanup(self):
        """清理资源"""
        logger.debug(f"[LocalAliasSandbox] 清理：{self.sandbox_id}")
        # 本地沙箱不需要特殊清理
    
    async def _cleanup_async(self):
        """异步清理资源"""
        logger.debug(f"[LocalAliasSandbox] 异步清理：{self.sandbox_id}")
        # 本地沙箱不需要特殊清理
    
    def _resolve_workspace_path(self, path: str) -> Path:
        """
        解析工作目录内的路径（安全检查）
        
        Args:
            path: 路径字符串（可以是绝对路径或相对于 /workspace）
            
        Returns:
            解析后的绝对路径
        """
        # 移除 /workspace 前缀
        if path.startswith("/workspace"):
            path = path[len("/workspace"):]
        
        # 解析路径
        resolved = (self.workspace_dir / path.lstrip("/")).resolve()
        
        # 安全检查：确保路径在工作目录内
        try:
            if not resolved.is_relative_to(self.workspace_dir):
                raise ValueError(
                    f"Path traversal detected: {path} resolves to {resolved}"
                )
        except (OSError, ValueError) as e:
            raise ValueError(f"Invalid path: {path}") from e
        
        return resolved
    
    # ========== 属性 ==========
    
    @property
    def workspace_path(self) -> str:
        """获取工作目录路径"""
        return str(self.workspace_dir)
    
    def get_info(self) -> dict:
        """获取沙箱信息"""
        return {
            "sandbox_id": self.sandbox_id,
            "type": "local",
            "workspace_dir": str(self.workspace_dir),
            "timeout": self.timeout,
        }
    
    @property
    def desktop_url(self) -> str:
        """
        获取桌面 URL（兼容 AliasSandbox 的 desktop_url 属性）
        
        本地沙箱没有 GUI，返回一个占位 URL
        """
        # 返回本地工作目录的 file:// URL 作为占位
        return f"file://{self.workspace_dir}"
    
    def is_healthy(self) -> bool:
        """
        检查沙箱是否健康
        
        Returns:
            bool: True 表示健康
        """
        # 本地沙箱只要工作目录存在就认为健康
        return self.workspace_dir.exists()
    
    def list_tools(self, tool_type: Optional[str] = None) -> dict:
        """
        列出可用工具
        
        Returns:
            dict: {category: {tool_name: tool_def}}
        """
        # 本地沙箱支持的工具列表
        return {
            "base": {
                "run_ipython_cell": {
                    "name": "run_ipython_cell",
                    "description": "Execute Python code in IPython cell",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "code": {"type": "string", "description": "Python code to execute"}
                        },
                        "required": ["code"]
                    }
                },
                "run_shell_command": {
                    "name": "run_shell_command",
                    "description": "Execute shell command",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "command": {"type": "string", "description": "Shell command to execute"}
                        },
                        "required": ["command"]
                    }
                },
                "read_file": {
                    "name": "read_file",
                    "description": "Read file content",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "path": {"type": "string", "description": "File path"}
                        },
                        "required": ["path"]
                    }
                },
                "write_file": {
                    "name": "write_file",
                    "description": "Write file content",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "path": {"type": "string", "description": "File path"},
                            "content": {"type": "string", "description": "File content"}
                        },
                        "required": ["path", "content"]
                    }
                },
                "list_directory": {
                    "name": "list_directory",
                    "description": "List directory contents",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "path": {"type": "string", "description": "Directory path"}
                        },
                        "required": ["path"]
                    }
                },
                "directory_tree": {
                    "name": "directory_tree",
                    "description": "Get directory tree structure as JSON",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "path": {"type": "string", "description": "Directory path"}
                        },
                        "required": ["path"]
                    }
                },
                "create_directory": {
                    "name": "create_directory",
                    "description": "Create directory",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "path": {"type": "string", "description": "Directory path"}
                        },
                        "required": ["path"]
                    }
                },
                "delete_file": {
                    "name": "delete_file",
                    "description": "Delete file",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "path": {"type": "string", "description": "File path"}
                        },
                        "required": ["path"]
                    }
                },
                "delete_directory": {
                    "name": "delete_directory",
                    "description": "Delete directory",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "path": {"type": "string", "description": "Directory path"}
                        },
                        "required": ["path"]
                    }
                },
                "edit_file": {
                    "name": "edit_file",
                    "description": "Edit file content by replacing old_text with new_text",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "path": {"type": "string", "description": "File path to edit"},
                            "old_text": {"type": "string", "description": "Text to find and replace"},
                            "new_text": {"type": "string", "description": "New text to replace with"}
                        },
                        "required": ["path", "old_text", "new_text"]
                    }
                },
                "list_allowed_directories": {
                    "name": "list_allowed_directories",
                    "description": "List directories that the sandbox is allowed to access",
                    "parameters": {
                        "type": "object",
                        "properties": {},
                        "required": []
                    }
                },
                "search_files": {
                    "name": "search_files",
                    "description": "Search for files matching a pattern in a directory",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "path": {"type": "string", "description": "Directory path to search in"},
                            "pattern": {"type": "string", "description": "Search pattern (supports wildcards like *.py)"}
                        },
                        "required": ["path", "pattern"]
                    }
                }
            }
        }
