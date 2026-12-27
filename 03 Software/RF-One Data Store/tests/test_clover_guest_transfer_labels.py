from rfone_data_store.technical.connectors.clover.parser import parse_guest_number

def test_guest_transfer_labels():
    for label, expected in [
        ("Guest 1", 1), ("Guest 2 (From Table #12)", 2),
        ("Guest 3 (From Table PT11)", 3), ("Guest 5 (From Table In16)", 5),
        ("Guest 8 (From Table In16)", 8), ("Guest 3 (From Table )", None),
        ("Table PT11", None), ("Guest 6 extra", None), (None, None), ("", None),
    ]:
        assert parse_guest_number(label) == expected
