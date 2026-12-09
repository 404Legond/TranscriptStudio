# Transcript JSON (v1)

What `core.Transcript.to_dict()` stores and `GET /api/transcript/{id}` returns.

```json
{
  "id": "0123456789ab",             // 12 lowercase hex chars
  "source": "youtube",              // platform: "youtube" | "ramsey" | "collegeboard"
  "method": "captions",             // "captions" | "auto_captions" | "whisper"
  "title": "Lesson title",
  "url": "https://www.youtube.com/watch?v=…",
  "language": "en",                 // BCP-47-ish code, may be ""
  "created": 1792137600.0,          // unix seconds (stored)
  "segments": [ {"start": 0.0, "end": 2.4, "text": "Hello."} ],  // seconds, ordered, text is plain text
  "note": "",                       // optional free text shown under the title
  "engine": null                    // optional string or null (default null); only meaningful when method is "whisper",
                                    // e.g. "small" (local) or "whisper-1" (OpenAI). null and "" both mean absent
}
```

The API adds read-only, derived fields (not stored):

| field | value |
|---|---|
| `created_at` | ISO-8601 UTC string from `created`, e.g. `2026-10-15T00:00:00Z` |
| `source_kind` | `source` if it is `youtube`/`ramsey`/`collegeboard`, else `unknown` |
| `engine` | normalised: trimmed string, or `null` when missing/empty |
| `method_kind` | `method` normalised to `captions`/`auto_captions`/`whisper`, else `unknown` |

`GET /api/history` returns summaries: `id, source, url, title, method, created, words` plus the same derived fields.

## Rules
- Clients render all text (title, segment text, url, note) as plain text, never as HTML.
- The reader shows `source_kind, method_kind`, e.g. "YouTube, auto-captions", or "Ramsey · Whisper (small)" or "YouTube · Captions" when `engine` is set; any unknown value shows as "unknown".
- Ramsey transcripts use `method` `captions` (Ramsey's own CC) or `whisper` (audio captured only where no DRM).
- AP Classroom (`collegeboard`) transcripts use `method` `captions` (Wistia embed captions) or `whisper` (audio captured only where no DRM).

## Known mismatches (to reconcile at merge)
- main `d484311` writes legacy `method` strings: `"captions"`, `"captions (auto-generated)"`,
  `"local whisper (<model>)"`, `"openai …"`. `core.method_kind()` maps these, so old history still reads correctly.
  New code should write the exact enum values.
- `feat/youtube` (unmerged) records provenance in `method` — compatible with this spec if it uses the enum.
- `feat/ramsey` (unmerged) was reported to use `Transcript.source` for provenance; under this contract
  `source` must stay the platform (`ramsey`) and provenance goes in `method`.
- Earlier drafts put provenance in `source` (`auto_captions`, `ramsey_whisper`, …). Superseded.
