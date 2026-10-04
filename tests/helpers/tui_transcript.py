from austere.tui.transcript.render import render_block


def _text(store):
    return "\n".join("".join(text for _style, text in row) for block in store.blocks for row in render_block(block, 80))
