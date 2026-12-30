from typing import TYPE_CHECKING, Any

from pypdfbox._lazy_exports import attach as _attach

if TYPE_CHECKING:
    from .annotation_filter import AnnotationFilter
    from .pd_annotation import PDAnnotation
    from .pd_annotation_caret import PDAnnotationCaret
    from .pd_annotation_file_attachment import PDAnnotationFileAttachment
    from .pd_annotation_free_text import PDAnnotationFreeText
    from .pd_annotation_highlight import PDAnnotationHighlight
    from .pd_annotation_ink import PDAnnotationInk
    from .pd_annotation_line import PDAnnotationLine
    from .pd_annotation_link import PDAnnotationLink
    from .pd_annotation_markup import PDAnnotationMarkup
    from .pd_annotation_polygon import PDAnnotationPolygon
    from .pd_annotation_polyline import PDAnnotationPolyline
    from .pd_annotation_popup import PDAnnotationPopup
    from .pd_annotation_printer_mark import PDAnnotationPrinterMark
    from .pd_annotation_projection import PDAnnotationProjection
    from .pd_annotation_redaction import PDAnnotationRedaction
    from .pd_annotation_redaction import PDAnnotationRedaction as PDAnnotationRedact
    from .pd_annotation_rubber_stamp import PDAnnotationRubberStamp
    from .pd_annotation_screen import PDAnnotationScreen
    from .pd_annotation_sound import PDAnnotationSound
    from .pd_annotation_square_circle import (
        PDAnnotationCircle,
        PDAnnotationSquare,
        PDAnnotationSquareCircle,
    )
    from .pd_annotation_squiggly import PDAnnotationSquiggly
    from .pd_annotation_stamp import PDAnnotationStamp
    from .pd_annotation_strikeout import PDAnnotationStrikeout
    from .pd_annotation_text import PDAnnotationText
    from .pd_annotation_text_markup import PDAnnotationTextMarkup
    from .pd_annotation_three_d import PDAnnotation3D
    from .pd_annotation_trap_net import PDAnnotationTrapNet
    from .pd_annotation_underline import PDAnnotationUnderline
    from .pd_annotation_unknown import PDAnnotationUnknown
    from .pd_annotation_watermark import PDAnnotationWatermark
    from .pd_annotation_widget import PDAnnotationWidget
    from .pd_appearance_characteristics_dictionary import PDAppearanceCharacteristicsDictionary
    from .pd_appearance_content_stream import PDAppearanceContentStream
    from .pd_appearance_dictionary import PDAppearanceDictionary
    from .pd_appearance_entry import PDAppearanceEntry
    from .pd_appearance_stream import PDAppearanceStream
    from .pd_border_effect_dictionary import PDBorderEffectDictionary
    from .pd_border_style_dictionary import PDBorderStyleDictionary
    from .pd_external_data_dictionary import PDExternalDataDictionary
    from .pd_icon_fit import PDIconFit
    from .pd_ink_list import PDInkList
    from .pd_line_info import PDLineInfo
    from .pd_movie import PDMovie
    from .pd_movie_activation import PDMovieActivation
    from .pd_path_info import PDPathInfo
    from .pd_vertices import PDVertices

_lazy_getattr, __dir__ = _attach(
    __name__,
    {
        "AnnotationFilter": ".annotation_filter",
        "PDAnnotation": ".pd_annotation",
        "PDAnnotationCaret": ".pd_annotation_caret",
        "PDAnnotationFileAttachment": ".pd_annotation_file_attachment",
        "PDAnnotationFreeText": ".pd_annotation_free_text",
        "PDAnnotationHighlight": ".pd_annotation_highlight",
        "PDAnnotationInk": ".pd_annotation_ink",
        "PDAnnotationLine": ".pd_annotation_line",
        "PDAnnotationLink": ".pd_annotation_link",
        "PDAnnotationMarkup": ".pd_annotation_markup",
        "PDAnnotationPolygon": ".pd_annotation_polygon",
        "PDAnnotationPolyline": ".pd_annotation_polyline",
        "PDAnnotationPopup": ".pd_annotation_popup",
        "PDAnnotationPrinterMark": ".pd_annotation_printer_mark",
        "PDAnnotationProjection": ".pd_annotation_projection",
        "PDAnnotationRedaction": ".pd_annotation_redaction",
        "PDAnnotationRubberStamp": ".pd_annotation_rubber_stamp",
        "PDAnnotationScreen": ".pd_annotation_screen",
        "PDAnnotationSound": ".pd_annotation_sound",
        "PDAnnotationCircle": ".pd_annotation_square_circle",
        "PDAnnotationSquare": ".pd_annotation_square_circle",
        "PDAnnotationSquareCircle": ".pd_annotation_square_circle",
        "PDAnnotationSquiggly": ".pd_annotation_squiggly",
        "PDAnnotationStamp": ".pd_annotation_stamp",
        "PDAnnotationStrikeout": ".pd_annotation_strikeout",
        "PDAnnotationText": ".pd_annotation_text",
        "PDAnnotationTextMarkup": ".pd_annotation_text_markup",
        "PDAnnotation3D": ".pd_annotation_three_d",
        "PDAnnotationTrapNet": ".pd_annotation_trap_net",
        "PDAnnotationUnderline": ".pd_annotation_underline",
        "PDAnnotationUnknown": ".pd_annotation_unknown",
        "PDAnnotationWatermark": ".pd_annotation_watermark",
        "PDAnnotationWidget": ".pd_annotation_widget",
        "PDAppearanceCharacteristicsDictionary": ".pd_appearance_characteristics_dictionary",
        "PDAppearanceContentStream": ".pd_appearance_content_stream",
        "PDAppearanceDictionary": ".pd_appearance_dictionary",
        "PDAppearanceEntry": ".pd_appearance_entry",
        "PDAppearanceStream": ".pd_appearance_stream",
        "PDBorderEffectDictionary": ".pd_border_effect_dictionary",
        "PDBorderStyleDictionary": ".pd_border_style_dictionary",
        "PDExternalDataDictionary": ".pd_external_data_dictionary",
        "PDIconFit": ".pd_icon_fit",
        "PDInkList": ".pd_ink_list",
        "PDLineInfo": ".pd_line_info",
        "PDMovie": ".pd_movie",
        "PDMovieActivation": ".pd_movie_activation",
        "PDPathInfo": ".pd_path_info",
        "PDVertices": ".pd_vertices",
    },
)


def __getattr__(name: str) -> Any:
    if name == "PDAnnotationRedact":
        # Deprecated name; the module emits the DeprecationWarning.
        from . import pd_annotation_redact

        return pd_annotation_redact.PDAnnotationRedact
    return _lazy_getattr(name)


__all__ = [
    "AnnotationFilter",
    "PDAnnotation",
    "PDAnnotationCaret",
    "PDAnnotationCircle",
    "PDAnnotationFileAttachment",
    "PDAnnotationFreeText",
    "PDAnnotationHighlight",
    "PDAnnotationInk",
    "PDAnnotationLine",
    "PDAnnotationLink",
    "PDAnnotationMarkup",
    "PDAnnotationPolygon",
    "PDAnnotationPolyline",
    "PDAnnotationPopup",
    "PDAnnotationPrinterMark",
    "PDAnnotationProjection",
    "PDAnnotationRedact",
    "PDAnnotationRedaction",
    "PDAnnotationRubberStamp",
    "PDAnnotationScreen",
    "PDAnnotationSound",
    "PDAnnotationStamp",
    "PDAnnotationSquare",
    "PDAnnotationSquareCircle",
    "PDAnnotationSquiggly",
    "PDAnnotationStrikeout",
    "PDAnnotationText",
    "PDAnnotationTextMarkup",
    "PDAnnotation3D",
    "PDAnnotationTrapNet",
    "PDAnnotationUnderline",
    "PDAnnotationUnknown",
    "PDAnnotationWatermark",
    "PDAnnotationWidget",
    "PDAppearanceCharacteristicsDictionary",
    "PDAppearanceContentStream",
    "PDAppearanceDictionary",
    "PDAppearanceEntry",
    "PDAppearanceStream",
    "PDBorderEffectDictionary",
    "PDBorderStyleDictionary",
    "PDExternalDataDictionary",
    "PDIconFit",
    "PDInkList",
    "PDLineInfo",
    "PDMovie",
    "PDMovieActivation",
    "PDPathInfo",
    "PDVertices",
]
