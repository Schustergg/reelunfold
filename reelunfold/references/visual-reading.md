# Recording visual readings

Use the manifest returned by read-text. These indices and texts illustrate
the format; replace them with actual frame indices and text you inspected.

```json
{
  "reviewed_frames": [1, 2, 3],
  "observations": [
    {"frame": 1, "kind": "subtitle", "text": "Visible caption text", "legibility": "clear"},
    {"frame": 2, "kind": "reference", "text": "Book title — [illegible]", "legibility": "partial"},
    {"frame": 3, "kind": "on_screen_text", "text": "https://example.com/article", "legibility": "clear"}
  ]
}
```

`kind` accepts `subtitle` (speech captions), `title` (on-screen title),
`reference` (cited work or resource), and `on_screen_text` (other text, diagrams,
or URLs). `reviewed_frames` includes every frame actually inspected, even those
without text. Extraction alone does not count as inspection.

```text
python "<skill-directory>/scripts/reelunfold.py" annotate "<manifest.json>" --notes "<agent-notes.json>"
```

The command validates indices and derives timestamps from the manifest. It
writes visible-text.json, updates briefing.md and index.html, and collects
URLs in references.json. It performs no OCR or model calls: you supply the reading.

When annotating the same manifest again, provide accumulated notes: the command
replaces that report's observations. Other runs and manifests are unaffected.
Combine all chunks' readings and references in the final answer. Repeated text
in consecutive frames can be recorded once per occurrence; do not join sentences
across an unread gap.

Timestamps identify observed instants, not exact caption display boundaries.
`complete_transcript` stays false, even if all samples were inspected. Use
`legibility=partial` when some text is unreadable. External research must not
replace text you could not read.

Reference verification belongs in the summary: URLs collected by the script
remain not_checked because it does not open pages. Attribute web-confirmed
titles and authors to the consulted page; attribute the reference's presence
in the video or description to the original evidence.
