"""``PDAppearanceEntry.get_sub_dictionary`` iterates the appearance states in
the order of upstream's ``HashMap<COSName, PDAppearanceStream>``, which decides
the "first" on-state of a check box with several non-Off states (PDFBox 3.0.8
``ButtonStateFuzzProbe`` case 5)."""

from pypdfbox.cos import COSDictionary, COSName, COSStream
from pypdfbox.pdmodel.interactive.annotation.pd_appearance_entry import PDAppearanceEntry
from pypdfbox.pdmodel.interactive.form.pd_acro_form import PDAcroForm
from pypdfbox.pdmodel.interactive.form.pd_check_box import PDCheckBox


def _states(*names: str) -> COSDictionary:
    d = COSDictionary()
    for name in names:
        d.set_item(COSName.get_pdf_name(name), COSStream())
    d.set_item(COSName.get_pdf_name("Skipped"), COSName.get_pdf_name("NotAStream"))
    return d


def test_states_follow_java_hash_map_order() -> None:
    # Arrays.hashCode of the name bytes: Bbb -> bucket 0, Aaa -> 1, Off -> 15.
    entry = PDAppearanceEntry(_states("Off", "Aaa", "Bbb"))
    assert list(entry.get_sub_dictionary()) == ["Bbb", "Aaa", "Off"]


def test_check_box_first_on_value_matches_pdfbox() -> None:
    box = PDCheckBox(PDAcroForm())
    ap = COSDictionary()
    ap.set_item(COSName.get_pdf_name("N"), _states("Off", "Aaa", "Bbb"))
    box.get_cos_object().set_item(COSName.get_pdf_name("AP"), ap)
    # PDFBox 3.0.8 reports "Bbb" (HashMap order), not the first-inserted "Aaa".
    assert box.get_on_value() == "Bbb"
    assert list(box.get_on_values()) == ["Bbb"]


def test_single_on_state_is_unaffected() -> None:
    entry = PDAppearanceEntry(_states("Yes", "Off"))
    assert set(entry.get_sub_dictionary()) == {"Yes", "Off"}
