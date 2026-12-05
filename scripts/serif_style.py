"""Additive caption treatment learned from the seated original-demo reference."""

# The default Songti space is one quarter-em. Ordinary spaces render in both
# Pillow and native Jianying, without version-specific letter_spacing units.
TRACKING_SPACE = ' '


def serif_text(text):
    lines = text.strip().splitlines()
    return '\n'.join('「' + TRACKING_SPACE.join(line.strip()) + '」' for line in lines)

