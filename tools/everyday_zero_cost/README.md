# Everyday fiction review renders

Local CPU route with no paid GPU, API or credit calls. This creates review cuts, never a publication approval or a Golden Path success receipt.

Set TAYVORIQ_PRODUCTION_WORKDIR to the media/voice work directory and TAYVORIQ_EPISODE_CONFIG_DIR to the episode JSON directory. Put approved-narrator.flac and the licensed Pexels files with their source metadata under that work directory. Existing Chatterbox multilingual weights must be available locally.

Runtime used: Python 3.12, CPU PyTorch 2.6.0, Chatterbox 0.1.7, faster-whisper, SoundFile, NumPy and FFmpeg 7.1. Run generate_narration.py, check_narration.py and render_episodes.py in that order. REPAIR_NARRATION=1 retries failed scene transcriptions. Restore source in-points from the checked render timeline; do not substitute unrelated footage.

Narration uses original precision with memory-mapped checkpoints. Floating WAV samples are explicitly scaled when converted to PCM. Rendered speech, levels, crop framing and editorial limitations still require independent checks before release. The existing publication gates remain closed.
