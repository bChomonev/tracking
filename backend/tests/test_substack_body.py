from corridor.scripts.substack_body import convert

MD = """# Title
*Subtitle.*

## Brief

Hello.

- **Result:** 3-2.
- **Goals:** two.

Short version.

Data: FotMob.
"""


def test_list_items_become_paragraphs_and_subscribe_box_skips_them():
    doc = convert(MD, {})
    kinds = [n["type"] for n in doc["body"]["content"]]
    assert kinds == [
        "heading",
        "paragraph",
        "paragraph",
        "paragraph",
        "paragraph",
        "subscribeWidget",
        "paragraph",
    ]
    item = doc["body"]["content"][2]["content"]
    assert item[0] == {"type": "text", "marks": [{"type": "strong"}], "text": "Result:"}
    assert item[1]["text"] == " 3-2."
