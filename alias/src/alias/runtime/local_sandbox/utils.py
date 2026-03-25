# -*- coding: utf-8 -*-
"""
本地沙箱工具函数

提供文件操作的辅助函数
"""

from pathlib import Path
from typing import Optional, Dict, Any, List, Tuple, Union
import shutil
import requests


def download_file_local(url: str, save_path: str) -> bool:
    """
    下载文件到本地
    
    Args:
        url: 文件 URL
        save_path: 保存路径
        
    Returns:
        bool: 是否成功
    """
    try:
        response = requests.get(url, stream=True)
        response.raise_for_status()
        
        with open(save_path, 'wb') as f:
            for chunk in response.iter_content(chunk_size=8192):
                f.write(chunk)
        
        return True
    except Exception as e:
        print(f"Download failed: {e}")
        return False


def upload_file_local(file_path: str, url: str) -> bool:
    """
    上传文件到远程
    
    Args:
        file_path: 文件路径
        url: 上传 URL
        
    Returns:
        bool: 是否成功
    """
    try:
        with open(file_path, 'rb') as f:
            files = {'file': f}
            response = requests.post(url, files=files)
            response.raise_for_status()
        return True
    except Exception as e:
        print(f"Upload failed: {e}")
        return False


def list_directory_local(path: str) -> List[str]:
    """
    列出目录内容
    
    Args:
        path: 目录路径
        
    Returns:
        List[str]: 文件和目录列表
    """
    try:
        return os.listdir(path)
    except Exception as e:
        print(f"List directory failed: {e}")
        return []


def read_file_local(path: str, encoding: str = 'utf-8') -> Optional[str]:
    """
    读取文件内容
    
    Args:
        path: 文件路径
        encoding: 文件编码
        
    Returns:
        str: 文件内容，失败返回 None
    """
    try:
        with open(path, 'r', encoding=encoding) as f:
            return f.read()
    except Exception as e:
        print(f"Read file failed: {e}")
        return None


def write_file_local(path: str, content: str, encoding: str = 'utf-8') -> bool:
    """
    写入文件内容
    
    Args:
        path: 文件路径
        content: 文件内容
        encoding: 文件编码
        
    Returns:
        bool: 是否成功
    """
    try:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        with open(path, 'w', encoding=encoding) as f:
            f.write(content)
        return True
    except Exception as e:
        print(f"Write file failed: {e}")
        return False
