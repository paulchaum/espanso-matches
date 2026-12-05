#!/usr/bin/env python3
"""
Copied from https://github.com/ZeroSumQuant/claude-conversation-extractor/blob/main/src/extract_claude_logs.py

Extract clean conversation logs from Claude Code's internal JSONL files

This tool parses the undocumented JSONL format used by Claude Code to store
conversations locally in ~/.claude/projects/ and exports them as clean,
readable markdown files.
"""

import argparse
import html
import json
import re
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Tuple


class ClaudeConversationExtractor:
    """Extract and convert Claude Code conversations from JSONL to markdown."""

    def __init__(self, output_dir: Optional[Path] = None):
        """Initialize the extractor with Claude's directory and output location."""
        self.claude_dir = Path.home() / ".claude" / "projects"

        if output_dir:
            self.output_dir = Path(output_dir)
            self.output_dir.mkdir(parents=True, exist_ok=True)
        else:
            # Try multiple possible output directories
            possible_dirs = [
                Path.home() / "Desktop" / "Claude logs",
                Path.home() / "Documents" / "Claude logs",
                Path.home() / "Claude logs",
                Path.cwd() / "claude-logs",
            ]

            # Use the first directory we can create
            for dir_path in possible_dirs:
                try:
                    dir_path.mkdir(parents=True, exist_ok=True)
                    # Test if we can write to it
                    test_file = dir_path / ".test"
                    test_file.touch()
                    test_file.unlink()
                    self.output_dir = dir_path
                    break
                except Exception:
                    continue
            else:
                # Fallback to current directory
                self.output_dir = Path.cwd() / "claude-logs"
                self.output_dir.mkdir(exist_ok=True)

        print(f"📁 Saving logs to: {self.output_dir}")

    def find_sessions(self, project_path: Optional[str] = None) -> List[Path]:
        """Find all JSONL session files, sorted by most recent first."""
        if project_path:
            search_dir = self.claude_dir / project_path
        else:
            search_dir = self.claude_dir

        sessions = []
        if search_dir.exists():
            for jsonl_file in search_dir.rglob("*.jsonl"):
                sessions.append(jsonl_file)
        return sorted(sessions, key=lambda x: x.stat().st_mtime, reverse=True)

    def extract_conversation(self, jsonl_path: Path, detailed: bool = False) -> List[Dict[str, str]]:
        """Extract conversation messages from a JSONL file.
        
        Args:
            jsonl_path: Path to the JSONL file
            detailed: If True, include tool use, MCP responses, and system messages
        """
        conversation = []
        user_texts = set()  # texts of real user messages, to drop duplicate queued ones
        tool_use_ids = set()  # ids of tool calls already rendered
        tool_results: Dict[str, str] = {}  # tool_use_id -> formatted result

        try:
            with open(jsonl_path, "r", encoding="utf-8") as f:
                for line in f:
                    try:
                        entry = json.loads(line.strip())

                        # Extract user messages
                        if entry.get("type") == "user" and "message" in entry:
                            msg = entry["message"]
                            if isinstance(msg, dict) and msg.get("role") == "user":
                                content = msg.get("content", "")
                                text = self._extract_text_content(content)

                                if entry.get("isCompactSummary"):
                                    role = "compact_summary"
                                elif entry.get("isMeta"):
                                    # Written by Claude Code (skill content, image paths...), not typed
                                    role = "system"
                                else:
                                    role = "user"
                                    user_texts.add(text.strip())

                                if text and text.strip():
                                    conversation.append(
                                        {
                                            "role": role,
                                            "content": text,
                                            "timestamp": entry.get("timestamp", ""),
                                        }
                                    )

                                # Tool results are content blocks of user messages
                                if detailed and isinstance(content, list):
                                    for item in content:
                                        if isinstance(item, dict) and item.get("type") == "tool_result":
                                            output = self._tool_result_text(item.get("content", ""))
                                            prefix = "❌ Error:" if item.get("is_error") else "📤 Result:"
                                            tool_id = item.get("tool_use_id", "")
                                            if tool_id in tool_use_ids:
                                                # Shown under its tool call (see marker below)
                                                tool_results[tool_id] = f"{prefix}\n{self._fence(output)}"
                                                continue
                                            conversation.append(
                                                {
                                                    "role": "tool_result",
                                                    "content": f"{prefix}\n{output}",
                                                    "timestamp": entry.get("timestamp", ""),
                                                }
                                            )

                        # Extract assistant messages
                        elif entry.get("type") == "assistant" and "message" in entry:
                            msg = entry["message"]
                            if isinstance(msg, dict) and msg.get("role") == "assistant":
                                content = msg.get("content", [])
                                text = self._extract_text_content(content, detailed=detailed)
                                if detailed and isinstance(content, list):
                                    tool_use_ids.update(
                                        item.get("id", "") for item in content
                                        if isinstance(item, dict) and item.get("type") == "tool_use"
                                    )

                                if text and text.strip():
                                    conversation.append(
                                        {
                                            "role": "assistant",
                                            "content": text,
                                            "timestamp": entry.get("timestamp", ""),
                                        }
                                    )
                        
                        # Marks where the conversation was compacted (summary follows)
                        elif entry.get("type") == "system" and entry.get("subtype") == "compact_boundary":
                            meta = entry.get("compactMetadata") or {}
                            details = ", ".join(
                                str(x) for x in (
                                    meta.get("trigger"),
                                    f"{meta['preTokens']} → {meta['postTokens']} tokens"
                                    if "preTokens" in meta and "postTokens" in meta else None,
                                ) if x
                            )
                            conversation.append(
                                {
                                    "role": "system",
                                    "content": "🗜️ Conversation compacted" + (f" ({details})" if details else ""),
                                    "timestamp": entry.get("timestamp", ""),
                                }
                            )

                        elif entry.get("type") == "attachment":
                            attachment = entry.get("attachment") or {}
                            kind = attachment.get("type")

                            # Messages typed (or notifications received) while Claude was working
                            if kind == "queued_command":
                                text = self._extract_text_content(attachment.get("prompt", "")).strip()
                                if text.startswith("<task-notification"):
                                    if detailed:
                                        conversation.append(
                                            {
                                                "role": "system",
                                                "content": f"🔔 Background task notification\n{self._fence(text)}",
                                                "timestamp": entry.get("timestamp", ""),
                                            }
                                        )
                                elif text:
                                    conversation.append(
                                        {
                                            "role": "user",
                                            "content": text,
                                            "timestamp": entry.get("timestamp", ""),
                                            "queued": True,  # dropped below if also a user message
                                        }
                                    )

                            # Files attached with @file
                            elif kind == "file" and detailed:
                                path = attachment.get("filename", "")
                                conversation.append(
                                    {
                                        "role": "attachment",
                                        "content": f"📎 File: {path}\n{self._attached_file_text(attachment)}",
                                        "timestamp": entry.get("timestamp", ""),
                                    }
                                )

                    except json.JSONDecodeError:
                        continue
                    except Exception:
                        # Silently skip problematic entries
                        continue

        except Exception as e:
            print(f"❌ Error reading file {jsonl_path}: {e}")

        # A queued message usually also arrives later as a regular user message
        conversation = [
            msg for msg in conversation
            if not (msg.pop("queued", False) and msg["content"].strip() in user_texts)
        ]

        # Put each tool result under its tool call, then normalize line endings
        # (tool outputs may contain CRLF or bare CR)
        for msg in conversation:
            content = self.RESULT_MARKER.sub(
                lambda m: tool_results.get(m.group(1), ""), msg["content"]
            )
            msg["content"] = content.replace("\r\n", "\n").replace("\r", "\n")

        return conversation

    RESULT_MARKER = re.compile(r"\x00TOOL_RESULT:([^\x00]*)\x00")

    @staticmethod
    def _fence(text: str, lang: str = "") -> str:
        """Wrap text in a markdown code fence longer than any backtick run inside it."""
        longest = max((len(run) for run in re.findall(r"`+", text)), default=0)
        fence = "`" * max(3, longest + 1)
        return f"{fence}{lang}\n{text}\n{fence}"

    def _attached_file_text(self, attachment: dict) -> str:
        """Render the content of a file attached with @file, fenced."""
        content = attachment.get("content") or {}
        file_data = content.get("file") if isinstance(content, dict) else None
        if isinstance(file_data, dict) and isinstance(file_data.get("content"), str):
            return self._fence(file_data["content"])
        kind = content.get("type", "unknown") if isinstance(content, dict) else "unknown"
        return f"[{kind}]"

    @staticmethod
    def _tool_result_text(content) -> str:
        """Flatten a tool_result block's content (string or list of blocks)."""
        if isinstance(content, str):
            return content
        if isinstance(content, list):
            parts = []
            for block in content:
                if isinstance(block, dict):
                    if block.get("type") == "text":
                        parts.append(block.get("text", ""))
                    elif block.get("type") == "image":
                        parts.append("[image]")
                    else:
                        parts.append(f"[{block.get('type', 'unknown')}]")
            return "\n".join(parts)
        return str(content)

    def _extract_text_content(self, content, detailed: bool = False) -> str:
        """Extract text from various content formats Claude uses.
        
        Args:
            content: The content to extract from
            detailed: If True, include tool use blocks and other metadata
        """
        if isinstance(content, str):
            return content
        elif isinstance(content, list):
            # Extract text from content array
            text_parts = []
            for item in content:
                if isinstance(item, dict):
                    if item.get("type") == "text":
                        text_parts.append(item.get("text", ""))
                    elif item.get("type") == "image":
                        text_parts.append("🖼️ [image]")
                    elif detailed and item.get("type") == "thinking" and item.get("thinking", "").strip():
                        # Blank lines around the body so markdown renders inside <details>
                        text_parts.append(
                            f"<details>\n<summary>💭 Thinking</summary>\n\n"
                            f"{item['thinking'].strip()}\n\n</details>\n"
                        )
                    elif detailed and item.get("type") == "tool_use":
                        # Include tool use details in detailed mode
                        tool_name = item.get("name", "unknown")
                        tool_input = item.get("input", {})
                        text_parts.append(f"\n🔧 Using tool: {tool_name}")
                        text_parts.append(
                            f"Input:\n{self._fence(json.dumps(tool_input, indent=2, ensure_ascii=False), 'json')}\n"
                        )
                        # Replaced by the tool's result once it is read
                        text_parts.append(f"\x00TOOL_RESULT:{item.get('id', '')}\x00")
            return "\n".join(text_parts)
        else:
            return str(content)

    def display_conversation(self, jsonl_path: Path, detailed: bool = False) -> None:
        """Display a conversation in the terminal with pagination.
        
        Args:
            jsonl_path: Path to the JSONL file
            detailed: If True, include tool use and system messages
        """
        try:
            # Extract conversation
            messages = self.extract_conversation(jsonl_path, detailed=detailed)
            
            if not messages:
                print("❌ No messages found in conversation")
                return
            
            # Get session info
            session_id = jsonl_path.stem
            
            # Clear screen and show header
            print("\033[2J\033[H", end="")  # Clear screen
            print("=" * 60)
            print(f"📄 Viewing: {jsonl_path.parent.name}")
            print(f"Session: {session_id[:8]}...")
            
            # Get timestamp from first message
            first_timestamp = messages[0].get("timestamp", "")
            if first_timestamp:
                try:
                    dt = datetime.fromisoformat(first_timestamp.replace("Z", "+00:00"))
                    print(f"Date: {dt.strftime('%Y-%m-%d %H:%M:%S')}")
                except Exception:
                    pass
            
            print("=" * 60)
            print("↑↓ to scroll • Q to quit • Enter to continue\n")
            
            # Display messages with pagination
            lines_shown = 8  # Header lines
            lines_per_page = 30
            
            for i, msg in enumerate(messages):
                role = msg["role"]
                content = msg["content"]
                
                # Format role display
                if role == "user" or role == "human":
                    print(f"\n{'─' * 40}")
                    print(f"👤 HUMAN:")
                    print(f"{'─' * 40}")
                elif role == "assistant":
                    print(f"\n{'─' * 40}")
                    print(f"🤖 CLAUDE:")
                    print(f"{'─' * 40}")
                elif role == "tool_use":
                    print(f"\n🔧 TOOL USE:")
                elif role == "tool_result":
                    print(f"\n📤 TOOL RESULT:")
                elif role == "system":
                    print(f"\nℹ️ SYSTEM:")
                else:
                    print(f"\n{role.upper()}:")
                
                # Display content (limit very long messages)
                lines = content.split('\n')
                max_lines_per_msg = 50
                
                for line_idx, line in enumerate(lines[:max_lines_per_msg]):
                    # Wrap very long lines
                    if len(line) > 100:
                        line = line[:97] + "..."
                    print(line)
                    lines_shown += 1
                    
                    # Check if we need to paginate
                    if lines_shown >= lines_per_page:
                        response = input("\n[Enter] Continue • [Q] Quit: ").strip().upper()
                        if response == "Q":
                            print("\n👋 Stopped viewing")
                            return
                        # Clear screen for next page
                        print("\033[2J\033[H", end="")
                        lines_shown = 0
                
                if len(lines) > max_lines_per_msg:
                    print(f"... [{len(lines) - max_lines_per_msg} more lines truncated]")
                    lines_shown += 1
            
            print("\n" + "=" * 60)
            print("📄 End of conversation")
            print("=" * 60)
            input("\nPress Enter to continue...")
            
        except Exception as e:
            print(f"❌ Error displaying conversation: {e}")
            input("\nPress Enter to continue...")

    def get_session_title(self, jsonl_path: Path) -> Optional[str]:
        """Return the conversation title: custom (/rename) > agent name > AI-generated."""
        titles = {}
        try:
            with open(jsonl_path, "r", encoding="utf-8", errors="ignore") as f:
                for line in f:
                    if "Title" not in line and "agentName" not in line:
                        continue
                    try:
                        entry = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    t = entry.get("type")
                    if t == "custom-title" and entry.get("customTitle"):
                        titles["custom"] = entry["customTitle"]
                    elif t == "agent-name" and entry.get("agentName"):
                        titles["agent"] = entry["agentName"]
                    elif t == "ai-title" and entry.get("aiTitle"):
                        titles["ai"] = entry["aiTitle"]
        except OSError:
            return None
        return titles.get("custom") or titles.get("agent") or titles.get("ai")

    @staticmethod
    def _slugify_title(title: str, max_len: int = 80) -> str:
        """Make a title safe for a filename (keeps accents, drops separators)."""
        slug = re.sub(r'[\\/:*?"<>|\x00-\x1f]', " ", title)
        slug = re.sub(r"\s+", "-", slug.strip())
        slug = re.sub(r"-{2,}", "-", slug).strip("-.")
        return slug[:max_len].rstrip("-.")

    def describe_session(self, jsonl_path: Path) -> Tuple[Optional[str], Optional[str]]:
        """Return (title, parent_session_id) for a session file.

        Subagent sessions live in <project>/<parent-id>/subagents/agent-*.jsonl and
        have no title of their own: they take the parent conversation's title.
        """
        if jsonl_path.parent.name == "subagents":
            parent_dir = jsonl_path.parent.parent
            parent_id = parent_dir.name
            parent_file = parent_dir.parent / f"{parent_id}.jsonl"
            title = None
            if parent_file.exists():
                title = self.get_session_title(parent_file)
            return title or self.get_session_title(jsonl_path), parent_id
        return self.get_session_title(jsonl_path), None

    @staticmethod
    def _parse_timestamp(ts: str) -> Optional[datetime]:
        """Parse an ISO timestamp from the logs (UTC) into local time."""
        try:
            return datetime.fromisoformat(ts.replace("Z", "+00:00")).astimezone()
        except (ValueError, AttributeError):
            return None

    def _format_msg_time(self, ts: str) -> str:
        """Format a message timestamp as local 'YYYY-MM-DD HH:MM:SS' ('' if unknown)."""
        dt = self._parse_timestamp(ts) if ts else None
        return dt.strftime("%Y-%m-%d %H:%M:%S") if dt else ""

    def session_created_at(self, jsonl_path: Path) -> Optional[datetime]:
        """Return when a session was created, in local time.

        A forked session starts with copies of the original's messages, which keep
        their original timestamps (and carry a forkedFrom field): skip them.
        """
        first_ts = None
        try:
            with open(jsonl_path, "r", encoding="utf-8", errors="ignore") as f:
                for line in f:
                    if '"timestamp"' not in line:
                        continue
                    try:
                        entry = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    ts = entry.get("timestamp")
                    if not ts:
                        continue
                    first_ts = first_ts or ts
                    if not entry.get("forkedFrom"):
                        return self._parse_timestamp(ts)
        except OSError:
            return None
        return self._parse_timestamp(first_ts) if first_ts else None

    def _resolve_created(
        self, conversation: List[Dict[str, str]], created: Optional[datetime]
    ) -> datetime:
        """Creation time if known, else the first message's time, else now."""
        if created is None:
            created = self._parse_timestamp(conversation[0].get("timestamp", ""))
        return created or datetime.now().astimezone()

    def _build_filename(
        self, created: datetime, session_id: str, ext: str, title: Optional[str] = None,
        parent_id: Optional[str] = None,
    ) -> str:
        date_str = created.strftime("%Y-%m-%d_%H-%M-%S")
        if parent_id:
            # e.g. 91a6900b-agent-af6512de
            file_id = f"{parent_id[:8]}-{session_id[:14]}"
        else:
            file_id = session_id[:8]
        slug = self._slugify_title(title) if title else ""
        if slug:
            return f"{date_str}-{slug}-{file_id}.{ext}"
        return f"claude-conversation-{date_str}-{file_id}.{ext}"

    def save_as_markdown(
        self, conversation: List[Dict[str, str]], session_id: str,
        title: Optional[str] = None, parent_id: Optional[str] = None,
        created: Optional[datetime] = None,
    ) -> Optional[Path]:
        """Save conversation as clean markdown file."""
        if not conversation:
            return None

        created = self._resolve_created(conversation, created)
        filename = self._build_filename(created, session_id, "md", title, parent_id)
        output_path = self.output_dir / filename

        with open(output_path, "w", encoding="utf-8") as f:
            f.write(f"# {title}\n\n" if title else "# Claude Conversation Log\n\n")
            f.write(f"Session ID: {session_id}\n")
            f.write(f"Date: {created.strftime('%Y-%m-%d %H:%M:%S')}")
            f.write("\n\n---\n\n")

            for msg in conversation:
                role = msg["role"]
                content = msg["content"]
                when = self._format_msg_time(msg.get("timestamp", ""))
                when = f" {when}" if when else ""

                if role == "user":
                    f.write(f"## 👤 User{when}\n\n")
                    f.write(f"{content}\n\n")
                elif role == "assistant":
                    f.write(f"## 🤖 Claude{when}\n\n")
                    f.write(f"{content}\n\n")
                elif role == "tool_use":
                    f.write(f"### 🔧 Tool Use{when}\n\n")
                    f.write(f"{content}\n\n")
                elif role == "tool_result":
                    f.write(f"### 📤 Tool Result{when}\n\n")
                    f.write(f"{content}\n\n")
                elif role == "system":
                    f.write(f"### ℹ️ System{when}\n\n")
                    f.write(f"{content}\n\n")
                elif role == "compact_summary":
                    f.write(f"## 🗜️ Compaction Summary{when}\n\n")
                    f.write(f"{content}\n\n")
                elif role == "attachment":
                    f.write(f"### 📎 Attachment{when}\n\n")
                    f.write(f"{content}\n\n")
                else:
                    f.write(f"## {role}{when}\n\n")
                    f.write(f"{content}\n\n")
                f.write("---\n\n")

        return output_path
    
    def save_as_json(
        self, conversation: List[Dict[str, str]], session_id: str,
        title: Optional[str] = None, parent_id: Optional[str] = None,
        created: Optional[datetime] = None,
    ) -> Optional[Path]:
        """Save conversation as JSON file."""
        if not conversation:
            return None

        created = self._resolve_created(conversation, created)
        date_str = created.strftime("%Y-%m-%d")
        filename = self._build_filename(created, session_id, "json", title, parent_id)
        output_path = self.output_dir / filename

        # Create JSON structure
        output = {
            "session_id": session_id,
            "title": title,
            "date": date_str,
            "message_count": len(conversation),
            "messages": conversation
        }

        with open(output_path, "w", encoding="utf-8") as f:
            json.dump(output, f, indent=2, ensure_ascii=False)

        return output_path
    
    def save_as_html(
        self, conversation: List[Dict[str, str]], session_id: str,
        title: Optional[str] = None, parent_id: Optional[str] = None,
        created: Optional[datetime] = None,
    ) -> Optional[Path]:
        """Save conversation as HTML file with syntax highlighting."""
        if not conversation:
            return None

        created = self._resolve_created(conversation, created)
        date_str = created.strftime("%Y-%m-%d")
        time_str = created.strftime("%H:%M:%S")
        filename = self._build_filename(created, session_id, "html", title, parent_id)
        output_path = self.output_dir / filename

        # HTML template with modern styling
        html_content = f"""<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>{html.escape(title) if title else f"Claude Conversation - {session_id[:8]}"}</title>
    <style>
        body {{
            font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif;
            line-height: 1.6;
            color: #333;
            max-width: 900px;
            margin: 0 auto;
            padding: 20px;
            background: #f5f5f5;
        }}
        .header {{
            background: white;
            padding: 20px;
            border-radius: 8px;
            margin-bottom: 20px;
            box-shadow: 0 2px 4px rgba(0,0,0,0.1);
        }}
        h1 {{
            color: #2c3e50;
            margin: 0 0 10px 0;
        }}
        .metadata {{
            color: #666;
            font-size: 0.9em;
        }}
        .message {{
            background: white;
            padding: 15px 20px;
            margin-bottom: 15px;
            border-radius: 8px;
            box-shadow: 0 2px 4px rgba(0,0,0,0.1);
        }}
        .user {{
            border-left: 4px solid #3498db;
        }}
        .assistant {{
            border-left: 4px solid #2ecc71;
        }}
        .tool_use {{
            border-left: 4px solid #f39c12;
            background: #fffbf0;
        }}
        .tool_result {{
            border-left: 4px solid #e74c3c;
            background: #fff5f5;
        }}
        .system {{
            border-left: 4px solid #95a5a6;
            background: #f8f9fa;
        }}
        .role {{
            font-weight: bold;
            margin-bottom: 10px;
            display: flex;
            align-items: center;
        }}
        .content {{
            white-space: pre-wrap;
            word-wrap: break-word;
        }}
        pre {{
            background: #f4f4f4;
            padding: 10px;
            border-radius: 4px;
            overflow-x: auto;
        }}
        code {{
            background: #f4f4f4;
            padding: 2px 4px;
            border-radius: 3px;
            font-family: 'Courier New', monospace;
        }}
    </style>
</head>
<body>
    <div class="header">
        <h1>Claude Conversation Log</h1>
        <div class="metadata">
            <p>Session ID: {session_id}</p>
            <p>Date: {date_str} {time_str}</p>
            <p>Messages: {len(conversation)}</p>
        </div>
    </div>
"""

        with open(output_path, "w", encoding="utf-8") as f:
            f.write(html_content)
            
            for msg in conversation:
                role = msg["role"]
                content = msg["content"]
                
                # Escape HTML
                content = content.replace("&", "&amp;")
                content = content.replace("<", "&lt;")
                content = content.replace(">", "&gt;")
                
                role_display = {
                    "user": "👤 User",
                    "assistant": "🤖 Claude",
                    "tool_use": "🔧 Tool Use",
                    "tool_result": "📤 Tool Result",
                    "system": "ℹ️ System",
                    "compact_summary": "🗜️ Compaction Summary",
                    "attachment": "📎 Attachment",
                }.get(role, role)
                when = self._format_msg_time(msg.get("timestamp", ""))
                if when:
                    role_display += f" {when}"

                f.write(f'    <div class="message {role}">\n')
                f.write(f'        <div class="role">{role_display}</div>\n')
                f.write(f'        <div class="content">{content}</div>\n')
                f.write(f'    </div>\n')
            
            f.write("\n</body>\n</html>")

        return output_path

    def save_conversation(
        self, conversation: List[Dict[str, str]], session_id: str, format: str = "markdown",
        title: Optional[str] = None, parent_id: Optional[str] = None,
        created: Optional[datetime] = None,
    ) -> Optional[Path]:
        """Save conversation in the specified format.

        Args:
            conversation: The conversation data
            session_id: Session identifier
            format: Output format ('markdown', 'json', 'html')
            created: Session creation time (see session_created_at)
        """
        if format == "markdown":
            return self.save_as_markdown(conversation, session_id, title, parent_id, created)
        elif format == "json":
            return self.save_as_json(conversation, session_id, title, parent_id, created)
        elif format == "html":
            return self.save_as_html(conversation, session_id, title, parent_id, created)
        else:
            print(f"❌ Unsupported format: {format}")
            return None

    def get_conversation_preview(self, session_path: Path) -> Tuple[str, int]:
        """Get a preview of the conversation's first real user message and message count."""
        try:
            first_user_msg = ""
            msg_count = 0
            
            with open(session_path, 'r', encoding='utf-8') as f:
                for line in f:
                    msg_count += 1
                    if not first_user_msg:
                        try:
                            data = json.loads(line)
                            # Check for user message
                            if data.get("type") == "user" and "message" in data:
                                msg = data["message"]
                                if msg.get("role") == "user":
                                    content = msg.get("content", "")
                                    
                                    # Handle list content (common format in Claude JSONL)
                                    if isinstance(content, list):
                                        for item in content:
                                            if isinstance(item, dict) and item.get("type") == "text":
                                                text = item.get("text", "").strip()
                                                
                                                # Skip tool results
                                                if text.startswith("tool_use_id"):
                                                    continue
                                                
                                                # Skip interruption messages
                                                if "[Request interrupted" in text:
                                                    continue
                                                
                                                # Skip Claude's session continuation messages
                                                if "session is being continued" in text.lower():
                                                    continue
                                                
                                                # Remove XML-like tags (command messages, etc)
                                                import re
                                                text = re.sub(r'<[^>]+>', '', text).strip()
                                                
                                                # Skip command outputs  
                                                if "is running" in text and "…" in text:
                                                    continue
                                                
                                                # Handle image references - extract text after them
                                                if text.startswith("[Image #"):
                                                    parts = text.split("]", 1)
                                                    if len(parts) > 1:
                                                        text = parts[1].strip()
                                                
                                                # If we have real user text, use it
                                                if text and len(text) > 3:  # Lower threshold to catch "hello"
                                                    first_user_msg = text[:100].replace('\n', ' ')
                                                    break
                                    
                                    # Handle string content (less common but possible)
                                    elif isinstance(content, str):
                                        import re
                                        content = content.strip()
                                        
                                        # Remove XML-like tags
                                        content = re.sub(r'<[^>]+>', '', content).strip()
                                        
                                        # Skip command outputs
                                        if "is running" in content and "…" in content:
                                            continue
                                        
                                        # Skip Claude's session continuation messages
                                        if "session is being continued" in content.lower():
                                            continue
                                        
                                        # Skip tool results and interruptions
                                        if not content.startswith("tool_use_id") and "[Request interrupted" not in content:
                                            if content and len(content) > 3:  # Lower threshold to catch short messages
                                                first_user_msg = content[:100].replace('\n', ' ')
                        except json.JSONDecodeError:
                            continue
                            
            return first_user_msg or "No preview available", msg_count
        except Exception as e:
            return f"Error: {str(e)[:30]}", 0

    def list_recent_sessions(self, limit: int = None) -> List[Path]:
        """List recent sessions with details."""
        sessions = self.find_sessions()

        if not sessions:
            print("❌ No Claude sessions found in ~/.claude/projects/")
            print("💡 Make sure you've used Claude Code and have conversations saved.")
            return []

        print(f"\n📚 Found {len(sessions)} Claude sessions:\n")
        print("=" * 80)

        # Show all sessions if no limit specified
        sessions_to_show = sessions[:limit] if limit else sessions
        for i, session in enumerate(sessions_to_show, 1):
            # Clean up project name (remove hyphens, make readable)
            project = session.parent.name.replace('-', ' ').strip()
            if project.startswith("Users"):
                project = "~/" + "/".join(project.split()[2:]) if len(project.split()) > 2 else "Home"
            
            session_id = session.stem
            modified = datetime.fromtimestamp(session.stat().st_mtime)

            # Get file size
            size = session.stat().st_size
            size_kb = size / 1024
            
            # Get preview and message count
            preview, msg_count = self.get_conversation_preview(session)

            # Print formatted info
            print(f"\n{i}. 📁 {project}")
            print(f"   📄 Session: {session_id[:8]}...")
            print(f"   📅 Modified: {modified.strftime('%Y-%m-%d %H:%M')}")
            print(f"   💬 Messages: {msg_count}")
            print(f"   💾 Size: {size_kb:.1f} KB")
            print(f"   📝 Preview: \"{preview}...\"")

        print("\n" + "=" * 80)
        return sessions[:limit]

    def extract_multiple(
        self, sessions: List[Path], indices: List[int], 
        format: str = "markdown", detailed: bool = False, by_project: bool = False
    ) -> Tuple[int, int]:
        """Extract multiple sessions by index.

        Args:
            sessions: List of session paths
            indices: Indices to extract
            format: Output format ('markdown', 'json', 'html')
            detailed: If True, include tool use and system messages
            by_project: If True, save each session in a subfolder named after its project
        """
        success = 0
        total = len(indices)
        base_output_dir = self.output_dir

        for idx in indices:
            if 0 <= idx < len(sessions):
                session_path = sessions[idx]
                conversation = self.extract_conversation(session_path, detailed=detailed)
                if conversation:
                    title, parent_id = self.describe_session(session_path)
                    if by_project:
                        try:
                            project = session_path.relative_to(self.claude_dir).parts[0]
                        except ValueError:
                            project = session_path.parent.name
                        self.output_dir = base_output_dir / project
                        self.output_dir.mkdir(parents=True, exist_ok=True)
                    try:
                        output_path = self.save_conversation(
                            conversation, session_path.stem, format=format,
                            title=title, parent_id=parent_id,
                            created=self.session_created_at(session_path),
                        )
                    finally:
                        self.output_dir = base_output_dir
                    success += 1
                    msg_count = len(conversation)
                    shown = output_path.relative_to(base_output_dir) if by_project else output_path.name
                    print(
                        f"✅ {success}/{total}: {shown} "
                        f"({msg_count} messages)"
                    )
                else:
                    print(f"⏭️  Skipped session {idx + 1} (no conversation)")
            else:
                print(f"❌ Invalid session number: {idx + 1}")

        return success, total


def main():
    parser = argparse.ArgumentParser(
        description="Extract Claude Code conversations to clean markdown files",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  %(prog)s --list                    # List all available sessions
  %(prog)s --extract 1               # Extract the most recent session
  %(prog)s --extract 1,3,5           # Extract specific sessions
  %(prog)s --recent 5                # Extract 5 most recent sessions
  %(prog)s --all                     # Extract all sessions
  %(prog)s --output ~/my-logs        # Specify output directory
  %(prog)s --search "python error"   # Search conversations
  %(prog)s --search-regex "import.*" # Search with regex
  %(prog)s --format json --all       # Export all as JSON
  %(prog)s --format html --extract 1 # Export session 1 as HTML
  %(prog)s --detailed --extract 1    # Include tool use & system messages
  %(prog)s --all --by-project        # One subfolder per project
        """,
    )
    parser.add_argument("--list", action="store_true", help="List recent sessions")
    parser.add_argument(
        "--extract",
        type=str,
        help="Extract specific session(s) by number (comma-separated)",
    )
    parser.add_argument(
        "--all", "--logs", action="store_true", help="Extract all sessions"
    )
    parser.add_argument(
        "--recent", type=int, help="Extract N most recent sessions", default=0
    )
    parser.add_argument(
        "--output", type=str, help="Output directory for markdown files"
    )
    parser.add_argument(
        "--limit", type=int, help="Limit for --list command (default: show all)", default=None
    )
    parser.add_argument(
        "--interactive",
        "-i",
        "--start",
        "-s",
        action="store_true",
        help="Launch interactive UI for easy extraction",
    )
    parser.add_argument(
        "--export",
        type=str,
        help="Export mode: 'logs' for interactive UI",
    )

    # Search arguments
    parser.add_argument(
        "--search", type=str, help="Search conversations for text (smart search)"
    )
    parser.add_argument(
        "--search-regex", type=str, help="Search conversations using regex pattern"
    )
    parser.add_argument(
        "--search-date-from", type=str, help="Filter search from date (YYYY-MM-DD)"
    )
    parser.add_argument(
        "--search-date-to", type=str, help="Filter search to date (YYYY-MM-DD)"
    )
    parser.add_argument(
        "--search-speaker",
        choices=["human", "assistant", "both"],
        default="both",
        help="Filter search by speaker",
    )
    parser.add_argument(
        "--case-sensitive", action="store_true", help="Make search case-sensitive"
    )
    
    # Export format arguments
    parser.add_argument(
        "--format",
        choices=["markdown", "json", "html"],
        default="markdown",
        help="Output format for exported conversations (default: markdown)"
    )
    parser.add_argument(
        "--detailed",
        action="store_true",
        help="Include tool use, MCP responses, and system messages in export"
    )
    parser.add_argument(
        "--by-project",
        action="store_true",
        help="Save exports in one subfolder per Claude Code project (with --all, --recent, --extract)"
    )

    args = parser.parse_args()

    # Handle interactive mode
    if args.interactive or (args.export and args.export.lower() == "logs"):
        from interactive_ui import main as interactive_main

        interactive_main()
        return

    # Initialize extractor with optional output directory
    extractor = ClaudeConversationExtractor(args.output)

    # Handle search mode
    if args.search or args.search_regex:
        from datetime import datetime

        from search_conversations import ConversationSearcher

        searcher = ConversationSearcher()

        # Determine search mode and query
        if args.search_regex:
            query = args.search_regex
            mode = "regex"
        else:
            query = args.search
            mode = "smart"

        # Parse date filters
        date_from = None
        date_to = None
        if args.search_date_from:
            try:
                date_from = datetime.strptime(args.search_date_from, "%Y-%m-%d")
            except ValueError:
                print(f"❌ Invalid date format: {args.search_date_from}")
                return

        if args.search_date_to:
            try:
                date_to = datetime.strptime(args.search_date_to, "%Y-%m-%d")
            except ValueError:
                print(f"❌ Invalid date format: {args.search_date_to}")
                return

        # Speaker filter
        speaker_filter = None if args.search_speaker == "both" else args.search_speaker

        # Perform search
        print(f"🔍 Searching for: {query}")
        results = searcher.search(
            query=query,
            mode=mode,
            date_from=date_from,
            date_to=date_to,
            speaker_filter=speaker_filter,
            case_sensitive=args.case_sensitive,
            max_results=30,
        )

        if not results:
            print("❌ No matches found.")
            return

        print(f"\n✅ Found {len(results)} matches across conversations:")

        # Group and display results
        results_by_file = {}
        for result in results:
            if result.file_path not in results_by_file:
                results_by_file[result.file_path] = []
            results_by_file[result.file_path].append(result)

        # Store file paths for potential viewing
        file_paths_list = []
        for file_path, file_results in results_by_file.items():
            file_paths_list.append(file_path)
            print(f"\n{len(file_paths_list)}. 📄 {file_path.parent.name} ({len(file_results)} matches)")
            # Show first match preview
            first = file_results[0]
            print(f"   {first.speaker}: {first.matched_content[:100]}...")

        # Offer to view conversations
        if file_paths_list:
            print("\n" + "=" * 60)
            try:
                view_choice = input("\nView a conversation? Enter number (1-{}) or press Enter to skip: ".format(
                    len(file_paths_list))).strip()
                
                if view_choice.isdigit():
                    view_num = int(view_choice)
                    if 1 <= view_num <= len(file_paths_list):
                        selected_path = file_paths_list[view_num - 1]
                        extractor.display_conversation(selected_path, detailed=args.detailed)
                        
                        # Offer to extract after viewing
                        extract_choice = input("\n📤 Extract this conversation? (y/N): ").strip().lower()
                        if extract_choice == 'y':
                            conversation = extractor.extract_conversation(selected_path, detailed=args.detailed)
                            if conversation:
                                title, parent_id = extractor.describe_session(selected_path)
                                output = extractor.save_conversation(
                                    conversation, selected_path.stem, format=args.format,
                                    title=title, parent_id=parent_id,
                                    created=extractor.session_created_at(selected_path),
                                )
                                print(f"✅ Saved: {output.name}")
            except (EOFError, KeyboardInterrupt):
                print("\n👋 Cancelled")
        
        return

    # Default action is to list sessions
    if args.list or (
        not args.extract
        and not args.all
        and not args.recent
        and not args.search
        and not args.search_regex
    ):
        sessions = extractor.list_recent_sessions(args.limit)

        if sessions and not args.list:
            print("\nTo extract conversations:")
            print("  claude-extract --extract <number>      # Extract specific session")
            print("  claude-extract --recent 5              # Extract 5 most recent")
            print("  claude-extract --all                   # Extract all sessions")

    elif args.extract:
        sessions = extractor.find_sessions()

        # Parse comma-separated indices
        indices = []
        for num in args.extract.split(","):
            try:
                idx = int(num.strip()) - 1  # Convert to 0-based index
                indices.append(idx)
            except ValueError:
                print(f"❌ Invalid session number: {num}")
                continue

        if indices:
            print(f"\n📤 Extracting {len(indices)} session(s) as {args.format.upper()}...")
            if args.detailed:
                print("📋 Including detailed tool use and system messages")
            success, total = extractor.extract_multiple(
                sessions, indices, format=args.format, detailed=args.detailed,
            by_project=args.by_project,
            )
            print(f"\n✅ Successfully extracted {success}/{total} sessions")

    elif args.recent:
        sessions = extractor.find_sessions()
        limit = min(args.recent, len(sessions))
        print(f"\n📤 Extracting {limit} most recent sessions as {args.format.upper()}...")
        if args.detailed:
            print("📋 Including detailed tool use and system messages")

        indices = list(range(limit))
        success, total = extractor.extract_multiple(
            sessions, indices, format=args.format, detailed=args.detailed,
            by_project=args.by_project,
        )
        print(f"\n✅ Successfully extracted {success}/{total} sessions")

    elif args.all:
        sessions = extractor.find_sessions()
        print(f"\n📤 Extracting all {len(sessions)} sessions as {args.format.upper()}...")
        if args.detailed:
            print("📋 Including detailed tool use and system messages")

        indices = list(range(len(sessions)))
        success, total = extractor.extract_multiple(
            sessions, indices, format=args.format, detailed=args.detailed,
            by_project=args.by_project,
        )
        print(f"\n✅ Successfully extracted {success}/{total} sessions")


def launch_interactive():
    """Launch the interactive UI directly, or handle search if specified."""
    import sys
    
    # If no arguments provided, launch interactive UI
    if len(sys.argv) == 1:
        try:
            from .interactive_ui import main as interactive_main
        except ImportError:
            from interactive_ui import main as interactive_main
        interactive_main()
    # Check if 'search' was passed as an argument
    elif len(sys.argv) > 1 and sys.argv[1] == 'search':
        # Launch real-time search with viewing capability
        try:
            from .realtime_search import RealTimeSearch, create_smart_searcher
            from .search_conversations import ConversationSearcher
        except ImportError:
            from realtime_search import RealTimeSearch, create_smart_searcher
            from search_conversations import ConversationSearcher
        
        # Initialize components
        extractor = ClaudeConversationExtractor()
        searcher = ConversationSearcher()
        smart_searcher = create_smart_searcher(searcher)
        
        # Run search
        rts = RealTimeSearch(smart_searcher, extractor)
        selected_file = rts.run()
        
        if selected_file:
            # View the selected conversation
            extractor.display_conversation(selected_file)
            
            # Offer to extract
            try:
                extract_choice = input("\n📤 Extract this conversation? (y/N): ").strip().lower()
                if extract_choice == 'y':
                    conversation = extractor.extract_conversation(selected_file)
                    if conversation:
                        session_id = selected_file.stem
                        output = extractor.save_as_markdown(
                            conversation, session_id,
                            created=extractor.session_created_at(selected_file),
                        )
                        print(f"✅ Saved: {output.name}")
            except (EOFError, KeyboardInterrupt):
                print("\n👋 Cancelled")
    else:
        # If other arguments are provided, run the normal CLI
        main()


if __name__ == "__main__":
    main()