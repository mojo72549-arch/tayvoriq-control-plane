# Story/Trend Feedback Loop — staged implementation

User target 2026-12-02: preserve the verified Golden Path, move the next-series action after verified YouTube publication, retain manual TikTok action in archive, measure comparable platform performance and feed insights into future selection.

## Rules
- Required release target remains YouTube. TikTok is independent and can stay MANUAL_UPLOAD_REQUIRED. No fabricated publication receipts.
- Archive/review lineage (series_id, season_id, episode_id, episode_number) determines the next episode, not title text, UI click or planned catalog status.
- A planned next episode with no verified production plan is a preparation task, not authorization to render. Do not lift the paused profile or widen pilot authorization.
- Both Control Center and Telegram must consult the same publication semantics; Python dispatcher validates current receipts again. Published or out-of-order start attempts are rejected. Existing bound request retries retain their idempotency.
- Golden Path, quality gates, human video approval, existing cost caps and approved narration remain intact.
- Episode 3 mincemeat currently has a catalogue entry, not a fully verified story plan. Research, historical accuracy, independently supported claims, matching licensed visuals, voice and render proof are required first.

## Proposed learning phase (not a proven optimal mix)
20 eligible videos: 8 timely stories/trends, 6 history-to-present, 4 standalone true stories, 2 future/technology. Retain the proven regional/Germany policy for current news. Each story is independently understandable; no empty cliffhanger. Distribute formats across morning/evening to avoid confounding time and format. No forced weak topics.
Observe platform metrics at 24h, 72h and 168h, preserve actual observation times and missing values. Use matched windows and group medians, report sample sizes. After 10/20 videos review; propose editorial adjustments rather than changing weights on small samples. No paid promotion in this experiment without existing authorization.

## End-to-end acceptance (remaining integration)
1. Verified upload receipt → durable archive → next episode shown once → old start rejected on both channels and dispatcher.
2. Telegram and dashboard read identical state; if archive unavailable, fail closed for series starts; never fake a Telegram send or publication.
3. Manual TikTok publication receipt remains independent, later verification updates archive and tracking, not the next-episode pointer.
4. Collect platform metrics read-only at actual publication ages; never guess unavailable engagement or retention. API access and scope must be verified.
5. Analytics summary in Control Center archive plus Telegram. Tie observations to request/video IDs; compare within platform and age. Preserve editorial policy and quality gates.
6. Apply measured lessons only after explicit bounded policy review and verify the actual ranking adapter consumes them.
7. Test current worker and deployed dashboard end-to-end, including stale buttons, rejected videos, missing data, restart and concurrent start. Do not mark complete before observed runtime proof.

## Public performance adapter
The staged read-only collector queries YouTube videos.list every three hours, using only verified archive IDs and optional YOUTUBE_API_KEY. Actual views/likes/comments and publication age are recorded, missing values remain null, missed checkpoints are not backfilled, and API observations expire after 30 days. `/performance` reads the same state on Telegram. Private YouTube Analytics OAuth, TikTok Display access, proactive digest and ranking integration still require runtime verification. Public views alone cannot explain retention.

## Editorial delegation and production benchmark — 2026-12-02
The operator delegates topic selection and production for review; the final video approval is the sole ordinary human gate. The approved GARBO video 46871715159 is the stylistic reference (natural deep lively narration, supporting music, coherent moving visuals, only spoken captions). Its recorded narration is text-bound, not a generic TTS voice. The existing two-slot scheduler now checks the explicit editorial autonomy contract at request staging; the research prompt consumes the style brief. This changes neither publication authority nor the approved story rendering pin. Extra slots 3/4 remain disabled until serialized scheduling, recovery, independent pending reviews, and verified throughput are tested; the capacity recommendation is advisory. The mixed-format learning targets are not an excuse to force candidates. Planned stories require a verified source-bound production route and separate autonomous authority integration; do not use news as a fake historical wrapper. Full private voice/visual verification, automatic story preparation and platform-native analytics are outstanding.