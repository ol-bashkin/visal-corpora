import pytest


@pytest.fixture
def make_post():
    """Factory for realistic /posts.json items; override any field per test."""

    def _make(post_id: int = 1, **overrides) -> dict:
        post = {
            "id": post_id,
            "md5": f"md5-{post_id}",
            "rating": "g",
            "source": "https://example.com/artwork",
            "image_width": 1200,
            "image_height": 1600,
            "file_ext": "jpg",
            "file_size": 345678,
            "created_at": "2024-05-01T12:00:00.000+09:00",
            "file_url": f"https://cdn.donmai.us/original/{post_id}.jpg",
            "large_file_url": f"https://cdn.donmai.us/sample/{post_id}.jpg",
            "tag_string_general": "1girl track_jacket red_jacket",
            "tag_string_character": "some_character",
            "tag_string_copyright": "some_series",
            "tag_string_artist": "some_artist",
            "tag_string_meta": "official_art",
        }
        post.update(overrides)
        return post

    return _make
