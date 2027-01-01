from glances.globals import auto_unit


def test_negative_values_keep_the_unit():
    assert auto_unit(-2048) == '-2K'
    assert auto_unit(-1073741824) == '-1024M'
