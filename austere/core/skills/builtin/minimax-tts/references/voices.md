# Voice selection

Use this small selection when the user describes a voice instead of providing an ID. These are official display names, not guarantees about how a particular text will sound. Keep the default when no voice preference is given.

| User preference / display name | Exact voice ID |
| --- | --- |
| 温暖少女（默认） | `Chinese (Mandarin)_Warm_Girl` |
| 温润男声 | `Chinese (Mandarin)_Gentleman` |
| 温暖闺蜜 | `Chinese (Mandarin)_Warm_Bestie` |
| 新闻女声 | `Chinese (Mandarin)_News_Anchor` |
| 播报男声 | `Chinese (Mandarin)_Male_Announcer` |
| 甜美女声 | `Chinese (Mandarin)_Sweet_Lady` |
| 抒情男声 | `Chinese (Mandarin)_Lyrical_Voice` |
| 温柔学姐 | `Chinese (Mandarin)_Gentle_Senior` |
| 粤语温柔女声 | `Cantonese_GentleLady` |
| English Graceful Lady | `English_Graceful_Lady` |
| English Trustworthy Man | `English_Trustworthy_Man` |
| Japanese Kind Lady | `Japanese_KindLady` |

For other languages or styles, consult the [official system voice list](https://platform.minimax.cn/docs/faq/system-voice-id). Do not invent voice IDs or treat this shortlist as an exhaustive allowlist. A user-supplied existing custom voice ID can be passed directly; availability is determined by the user's MiniMax account.

Examples of adjustments: slightly slower delivery can use `--speed 0.9`; a softer sound can use `--intensity 20`; a deeper sound can use a modest negative `--modify-pitch`. These are starting points, not fixed mappings. Preserve explicit user values. `--pitch` changes the voice setting (-12–12); `--modify-pitch` changes the sound effect (-100–100). Neither creates a reusable new voice ID.

Source checked: 2026-10-08. Use the live official list when a voice is unavailable or a newer voice is requested.
