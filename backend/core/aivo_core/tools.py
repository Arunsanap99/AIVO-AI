"""Tool Registry & Dispatcher for Aivo Core."""

from __future__ import annotations

import asyncio
from typing import Any

from backend.engines.aivo_operator.operator import aivo_operator
from backend.engines.aivo_vision.vision import aivo_vision
from backend.engines.browser.browser_engine import browser_engine
from backend.engines.developer.dev_engine import get_git_workspace_status, run_authorized_cli
from backend.engines.memory.memory_engine import memory_engine
from backend.engines.productivity import documents as doc_engine
from backend.engines.system_control import native as sys_native

# Tools that mutate foreground window / keyboard / mouse and must hold _foreground_lock
FOREGROUND_TOOLS = {
    "open_application",
    "close_application",
    "click_control",
    "type_text",
    "select_menu",
    "fallback_click",
    "fallback_hotkey",
}

TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "name": "open_application",
        "description": "Launch a Windows application (e.g., chrome, notepad, calc, vscode, explorer, terminal).",
        "parameters": {
            "type": "object",
            "properties": {"app_name": {"type": "string", "description": "Application name or executable"}},
            "required": ["app_name"],
        },
    },
    {
        "name": "close_application",
        "description": "Gracefully close a running Windows application by process name (e.g., notepad, chrome).",
        "parameters": {
            "type": "object",
            "properties": {"process_name": {"type": "string", "description": "Process name to close"}},
            "required": ["process_name"],
        },
    },
    {
        "name": "discover_windows",
        "description": "List all currently visible top-level Windows applications and their titles.",
        "parameters": {"type": "object", "properties": {}},
    },
    {
        "name": "inspect_controls",
        "description": "Inspect Windows UI Automation controls (buttons, edits, menus) inside a window.",
        "parameters": {
            "type": "object",
            "properties": {
                "title_re": {"type": "string", "description": "Window title substring or regex"},
                "max_depth": {"type": "integer", "description": "Tree depth (default 3)"},
            },
            "required": ["title_re"],
        },
    },
    {
        "name": "click_control",
        "description": "Click or invoke a semantic UIA control inside a window by name.",
        "parameters": {
            "type": "object",
            "properties": {
                "title_re": {"type": "string", "description": "Window title substring"},
                "control_name": {"type": "string", "description": "Control name"},
                "control_type": {"type": "string", "description": "Optional UIA control type (Button, MenuItem, etc.)"},
            },
            "required": ["title_re", "control_name"],
        },
    },
    {
        "name": "type_text",
        "description": "Focus a window (and optional control) and type or paste text, optionally pressing Enter.",
        "parameters": {
            "type": "object",
            "properties": {
                "title_re": {"type": "string", "description": "Window title substring"},
                "text": {"type": "string", "description": "Text to type"},
                "control_name": {"type": "string", "description": "Optional control name to focus first"},
                "press_enter": {"type": "boolean", "description": "Press Enter after typing"},
            },
            "required": ["title_re", "text"],
        },
    },
    {
        "name": "select_menu",
        "description": "Select a menu item in a Windows application (e.g., 'File->Save As').",
        "parameters": {
            "type": "object",
            "properties": {
                "title_re": {"type": "string", "description": "Window title substring"},
                "menu_path": {"type": "string", "description": "Menu path like 'File->New'"},
            },
            "required": ["title_re", "menu_path"],
        },
    },
    {
        "name": "search_files",
        "description": "Search for files on disk matching a filename substring.",
        "parameters": {
            "type": "object",
            "properties": {
                "root_dir": {"type": "string", "description": "Directory to search (e.g., D:\\AVIO AI or C:\\Users\\HP)"},
                "query": {"type": "string", "description": "Filename substring to match"},
                "limit": {"type": "integer", "description": "Max results (default 15)"},
            },
            "required": ["root_dir", "query"],
        },
    },
    {
        "name": "move_file",
        "description": "Move a file from src to dst.",
        "parameters": {
            "type": "object",
            "properties": {
                "src": {"type": "string"},
                "dst": {"type": "string"},
            },
            "required": ["src", "dst"],
        },
    },
    {
        "name": "safe_delete_file",
        "description": "Safely move a file to the Windows Recycle Bin (requires confirmation).",
        "parameters": {
            "type": "object",
            "properties": {"file_path": {"type": "string"}},
            "required": ["file_path"],
        },
    },
    {
        "name": "system_metrics",
        "description": "Get live CPU, RAM, Disk, and NVIDIA GPU VRAM metrics.",
        "parameters": {"type": "object", "properties": {}},
    },
    {
        "name": "observe_screen",
        "description": "Capture the active window locally and extract text via Tesseract OCR (zero cloud tokens).",
        "parameters": {
            "type": "object",
            "properties": {"active_window_only": {"type": "boolean"}},
        },
    },
    {
        "name": "analyze_screen",
        "description": "Capture the screen and ask Gemini Vision a visual question (blocked on sensitive windows).",
        "parameters": {
            "type": "object",
            "properties": {
                "question": {"type": "string"},
                "active_window_only": {"type": "boolean"},
            },
            "required": ["question"],
        },
    },
    {
        "name": "open_file_default",
        "description": "Open a local file with its default Windows application.",
        "parameters": {
            "type": "object",
            "properties": {"file_path": {"type": "string"}},
            "required": ["file_path"],
        },
    },
    {
        "name": "browser_navigate",
        "description": "Open a website URL in Playwright-controlled Chrome/Edge and return page title and text preview.",
        "parameters": {
            "type": "object",
            "properties": {"url": {"type": "string"}},
            "required": ["url"],
        },
    },
    {
        "name": "browser_inspect_dom",
        "description": "Inspect interactive links, buttons, and inputs on the current browser page.",
        "parameters": {
            "type": "object",
            "properties": {"limit": {"type": "integer"}},
        },
    },
    {
        "name": "browser_click",
        "description": "Click a link or button in the browser by visible text or CSS selector.",
        "parameters": {
            "type": "object",
            "properties": {"text_or_selector": {"type": "string"}},
            "required": ["text_or_selector"],
        },
    },
    {
        "name": "browser_fill",
        "description": "Fill an input field in the browser by placeholder or CSS selector.",
        "parameters": {
            "type": "object",
            "properties": {
                "selector_or_placeholder": {"type": "string"},
                "value": {"type": "string"},
                "press_enter": {"type": "boolean"},
            },
            "required": ["selector_or_placeholder", "value"],
        },
    },
    {
        "name": "browser_download",
        "description": "Download an authorized file URL and verify completion.",
        "parameters": {
            "type": "object",
            "properties": {
                "url": {"type": "string"},
                "dest_dir": {"type": "string"},
            },
            "required": ["url"],
        },
    },
    {
        "name": "web_extract_article",
        "description": "Extract clean text from a webpage URL without opening a browser window.",
        "parameters": {
            "type": "object",
            "properties": {"url": {"type": "string"}},
            "required": ["url"],
        },
    },
    {
        "name": "discover_local_documents",
        "description": "Discover local PDF/DOCX/XLSX/PPTX/TXT/image documents inside a directory.",
        "parameters": {
            "type": "object",
            "properties": {
                "root_dir": {"type": "string"},
                "query": {"type": "string"},
                "limit": {"type": "integer"},
            },
            "required": ["root_dir"],
        },
    },
    {
        "name": "extract_document_text",
        "description": "Extract text and document classification from a local PDF, DOCX, XLSX, PPTX, TXT, or image.",
        "parameters": {
            "type": "object",
            "properties": {"file_path": {"type": "string"}},
            "required": ["file_path"],
        },
    },
    {
        "name": "create_docx_report",
        "description": "Create a formatted Word (.docx) document on disk.",
        "parameters": {
            "type": "object",
            "properties": {
                "output_path": {"type": "string"},
                "title": {"type": "string"},
                "heading": {"type": "string"},
                "body": {"type": "string"},
            },
            "required": ["output_path", "title", "heading", "body"],
        },
    },
    {
        "name": "git_workspace_status",
        "description": "Inspect Git status and recent checkpoints of the repository.",
        "parameters": {"type": "object", "properties": {}},
    },
    {
        "name": "run_authorized_cli",
        "description": "Run an allowlisted local dev command (git, python, pytest, node, npm, code).",
        "parameters": {
            "type": "object",
            "properties": {"command": {"type": "array", "items": {"type": "string"}}},
            "required": ["command"],
        },
    },
    {
        "name": "remember_fact",
        "description": "Persist an important user preference or project fact in Aivo Memory.",
        "parameters": {
            "type": "object",
            "properties": {"content": {"type": "string"}, "category": {"type": "string"}, "project": {"type": "string"}},
            "required": ["content"],
        },
    },
    {
        "name": "recall_memory",
        "description": "Recall stored preferences, facts, and project memories.",
        "parameters": {
            "type": "object",
            "properties": {"query": {"type": "string"}, "limit": {"type": "integer"}},
            "required": ["query"],
        },
    },
]


async def execute_tool(name: str, args: dict[str, Any]) -> Any:
    """Execute a registered Aivo tool by name."""
    if name == "open_application":
        res = aivo_operator.open_app(args["app_name"])
        await asyncio.sleep(0.8)  # Allow window to appear before subsequent UIA calls
        return res
    if name == "close_application":
        return aivo_operator.close_app(args["process_name"])
    if name == "discover_windows":
        return await aivo_operator.discover_windows()
    if name == "inspect_controls":
        return await aivo_operator.inspect_controls(args["title_re"], max_depth=int(args.get("max_depth", 3)))
    if name == "click_control":
        return await aivo_operator.click_control(
            args["title_re"], args["control_name"], control_type=args.get("control_type")
        )
    if name == "type_text":
        return await aivo_operator.type_text(
            args["title_re"],
            args["text"],
            control_name=args.get("control_name"),
            press_enter=bool(args.get("press_enter", False)),
        )
    if name == "select_menu":
        return await aivo_operator.select_menu(args["title_re"], args["menu_path"])
    if name == "search_files":
        return sys_native.search_files(args["root_dir"], args["query"], limit=int(args.get("limit", 15)))
    if name == "move_file":
        return sys_native.move_file(args["src"], args["dst"])
    if name == "safe_delete_file":
        return sys_native.safe_delete_to_recycle_bin(args["file_path"])
    if name == "system_metrics":
        return sys_native.get_system_metrics()
    if name == "observe_screen":
        return await aivo_vision.observe_and_ocr(active_window_only=bool(args.get("active_window_only", True)))
    if name == "analyze_screen":
        return await aivo_vision.analyze_with_vlm(
            args["question"], active_window_only=bool(args.get("active_window_only", True))
        )
    if name == "open_file_default":
        return sys_native.open_file_default(args["file_path"])
    if name == "browser_navigate":
        return await browser_engine.navigate(args["url"])
    if name == "browser_inspect_dom":
        return await browser_engine.inspect_dom(limit=int(args.get("limit", 35)))
    if name == "browser_click":
        return await browser_engine.click(args["text_or_selector"])
    if name == "browser_fill":
        return await browser_engine.fill(
            args["selector_or_placeholder"],
            args["value"],
            press_enter=bool(args.get("press_enter", False)),
        )
    if name == "browser_download":
        return await browser_engine.download_file(args["url"], dest_dir=args.get("dest_dir"))
    if name == "web_extract_article":
        return await browser_engine.extract_article(args["url"])
    if name == "discover_local_documents":
        return doc_engine.discover_local_documents(
            args["root_dir"], query=args.get("query", ""), limit=int(args.get("limit", 25))
        )
    if name == "extract_document_text":
        return doc_engine.extract_document_text(args["file_path"])
    if name == "create_docx_report":
        return doc_engine.create_docx_report(
            args["output_path"], args["title"], [(args["heading"], args["body"])]
        )
    if name == "git_workspace_status":
        return get_git_workspace_status()
    if name == "run_authorized_cli":
        return run_authorized_cli([str(c) for c in args["command"]])
    if name == "remember_fact":
        return await memory_engine.remember(
            args["content"], category=args.get("category", "fact"), project=args.get("project", "global")
        )
    if name == "recall_memory":
        return await memory_engine.recall(args["query"], limit=int(args.get("limit", 5)))
    return {"status": "error", "error": f"Unknown tool: {name}"}
