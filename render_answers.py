"""Optional, bounded Markdown → HTML/MathML conversion for the browser view."""
import asyncio
import shutil


READER = ('markdown_strict-raw_html+backtick_code_blocks+fenced_code_blocks'
          '+pipe_tables+strikeout+tex_math_dollars+tex_math_single_backslash')


async def render_answers(answers):
    pandoc = shutil.which('pandoc')
    if not pandoc:
        return
    for answer in answers:
        data = answer['text'].encode('utf-8')
        if len(data) > 64 * 1024:
            continue
        proc = None
        try:
            proc = await asyncio.create_subprocess_exec(
                pandoc, '+RTS', '-M64m', '-RTS', '--from', READER, '--to', 'html5',
                '--mathml', '--no-highlight', '--wrap=none', stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
            output, _ = await asyncio.wait_for(proc.communicate(data), timeout=2)
            if proc.returncode == 0 and len(output) <= 512 * 1024:
                answer['markup'] = output.decode('utf-8')
        except (OSError, TimeoutError, UnicodeError):
            pass  # Formatting must never discard an answer or prevent voting.
        finally:
            if proc is not None and proc.returncode is None:
                try:
                    proc.kill()
                except ProcessLookupError:
                    pass
                await proc.wait()