"""Exercise the speech and scene-planning entry points from the selected production revision."""

import json
import sys
from pathlib import Path


def check(request_path, implementation):
    sys.path.insert(0, str(Path(implementation).resolve()))
    import tayvoriq_dual_platform_render_v11 as speech
    import tayvoriq_editorial_visual_standard_v1 as visual
    import tayvoriq_retention_v5 as retention

    request = json.loads(Path(request_path).read_text())
    source = request['source_context']
    story = source['story_first_script_body']
    subject = source['cinematic_brief']['opening_visual']['subject']
    contract = retention.contract_from_request(request)
    assert contract['approved_story_body'] == story
    approved = speech._verified_request_editorial(source)
    assert approved, (request['topic'], speech._story_first_issues(story))
    for platform, count in (('youtube_shorts', 7), ('tiktok', 6)):
        package = {**speech._to_legacy(approved), 'source_context': source, 'topic': request['topic'], 'platform': platform}
        package = retention.apply_to_package(package, contract)
        plan, _ = visual.apply_platform_editorial_identity(package, topic=request['topic'], platform=platform, target_duration=35)
        assert plan['script_body'] == story and plan['script'].startswith(story + ' ')
        assert len(plan['scenes']) == count
        assert plan['scenes'][0]['render_mode'] == 'broll' and plan['scenes'][0]['visual_query'].startswith(subject + ' ')
        print(f"{platform} / {request['topic']} / {count} scenes / {subject}")


if __name__ == '__main__':
    check(*sys.argv[1:])
