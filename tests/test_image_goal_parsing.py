"""A goal names two things: what to draw, and where to put it. Keep them apart.

2026-09-05, on the real system: "Generate an image of a red cube on a white table and save
it to the workspace as redcube.png" produced a file called
``a_red_cube_on_a_white_table_and_save_it_to_the_workspace_as_redcube.png.png`` -- and the
diffusion prompt handed to SDXL was the whole sentence, so the model was asked to render the
words "save it to the workspace as redcube.png" as part of the picture.

The run reported success, and by its own criteria it WAS a success: an artifact existed under
/workspace and a path was returned. That is the failure worth remembering -- the gate was
right, the parse was wrong, and nothing downstream could tell.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "openfist-service"))

from openfist_main import split_image_subject_and_filename  # noqa: E402


def test_the_save_clause_does_not_become_part_of_the_picture():
    subject, filename = split_image_subject_and_filename(
        "a red cube on a white table and save it to the workspace as redcube.png")
    assert subject == "a red cube on a white table"
    assert "save" not in subject.lower()


def test_the_filename_the_user_asked_for_is_the_filename_they_get():
    _, filename = split_image_subject_and_filename(
        "a red cube on a white table and save it to the workspace as redcube.png")
    assert filename == "redcube.png"


def test_a_plain_subject_is_left_exactly_alone():
    subject, filename = split_image_subject_and_filename("a scary clown holding a balloon")
    assert subject == "a scary clown holding a balloon"
    assert filename == ""


def test_a_subject_that_merely_contains_a_save_like_word_is_not_truncated():
    """"lifesaver" is not an instruction. Word boundaries matter."""
    subject, _ = split_image_subject_and_filename("a lifesaver ring floating in a pool")
    assert subject == "a lifesaver ring floating in a pool"


def test_other_destination_verbs_are_stripped_too():
    for phrasing in (
        "a blue whale, then write it to whale.png",
        "a blue whale and export it as whale.png",
        "a blue whale; put it in whale.png",
    ):
        subject, filename = split_image_subject_and_filename(phrasing)
        assert subject == "a blue whale", phrasing
        assert filename == "whale.png", phrasing


def test_an_all_destination_string_keeps_something_to_draw():
    """An empty prompt to a diffusion model is a wasted GPU minute and a garbage image."""
    subject, _ = split_image_subject_and_filename("save it to the workspace as x.png")
    assert subject


def test_a_quoted_filename_is_still_found():
    _, filename = split_image_subject_and_filename('a red cube, save it as "redcube.png"')
    assert filename == "redcube.png"


def test_the_extension_is_not_doubled():
    """The old path appended '.png' to a slug that already ended in '.png'."""
    _, filename = split_image_subject_and_filename(
        "a red cube and save it to the workspace as redcube.png")
    assert filename.count(".png") == 1


def test_a_filename_shaped_word_inside_the_subject_is_not_a_destination():
    """The filename is looked for in the destination clause, not the whole sentence."""
    subject, filename = split_image_subject_and_filename("a bird in flight.png")
    assert subject == "a bird in flight.png"
    assert filename == ""
