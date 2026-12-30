# CHANGES

How pypdfbox behaves differently from upstream Apache PDFBox, and what changed
in each release since 1.0.0. Routine camelCase to snake_case renames are not
listed.

## Format

- A behavior change goes under **Unreleased** in the release log as one
  bullet. If it leaves pypdfbox behaving differently from PDFBox 3.0.8, also
  add or update a one-line entry in **Active divergences**.
- Per-file porting attribution is in [`PROVENANCE.md`](PROVENANCE.md).

## Project-wide deviations vs upstream

- **No `preflight` module.** Apache PDFBox 4.0 removes Preflight; we follow that decision. PDF/A and PDF/UA validation is out of scope; users can plug in any external validator they choose. The pypdfbox repo intentionally has no dependency on, nor scaffolding for, any specific validator (GPL-licensed tools in particular are not used, per the project's forbidden-license list).
- **No commons-logging / log4j.** Python `logging` (stdlib) is used throughout.
- **Method naming.** Java camelCase → Python snake_case across the entire API surface. Semantics unchanged.
- **Upstream baseline.** Apache PDFBox 3.0.8, the latest release, plus settled fixes from the unreleased 3.0.9.

## Active divergences vs upstream

The baseline is Apache PDFBox 3.0.8 (also the oracle jar). This section lists only behavior that differs from it today. Fixes that brought pypdfbox to parity are in the release log below.

### Forward-ports from the unreleased PDFBox 3.0.9

These match the upstream 3.0 branch, so they differ from the 3.0.8 baseline and oracle jar.

- **Filters and functions.** PDFBOX-6330 (ASCII85 and ASCIIHex skip all PDF whitespace, including inside a hex pair), 6317 (`ASCII85InputStream` uses the filter's decoder; a missing `~>` ends the last group), 6304 (predictor rejects a non-positive row length), 6331 (type 4 integer `not`, `roll` modulo n, Java-style `eq`/`ne`), 6320 (malformed type 4 programs raise `OSError`), 6332, 6333 (type 0 and type 3 bounds checks), 6384 (predictor row length without int overflow), 6362 (type 4 stack, depth and instruction limits), 6385 (type 0 sample table sized from the sample data), 6321 (an invalid ASCIIHex digit decodes as 0, not -1).
- **Parsing and COS.** PDFBOX-6167 (an escaped `\)` in a literal string is always a literal `)`), 6200 (`COSUpdateState` links substructures iteratively), 6286 (`PDPageTree.get()` clears its visited set on every error path), 6388 (each object stream read once; failed streams not retried), 6390 (brute-force xref candidates searched once and used once), 6351 (inline image data keeps its last two bytes at a premature EOF).
- **Fonts.** PDFBOX-3293 (TrueType hinting, off by default: `PDFRenderer.set_hinting_enabled`, `-hinting`), 6287 and follow-ups (shared encode and string-width caches on `PDFont`, per-code `PDCIDFont` width cache, one-byte default `read_code`), 6249 (CID substitution accepts Identity-ordered fonts such as Noto Sans CJK, prefers regular weight, masks bad Noto code page bits), 6251, 5953, 6292, 6293 (non-embedded CIDFontType2 substitute handling, `is_encoded_via_substitute`), 5960 (TrueType with both Symbolic and NonSymbolic flags maps by glyph name first), 6319 (malformed `/W` and `/W2` arrays warn and skip like upstream; `/W` ranges kept unexpanded, single widths first), 6344 (Type 2 fixed-point operand in 1/65536 units), 6288 and 5384 (non-embedded Identity CIDFontType2 uses CID as GID when the substitute is the same font), 6322 (underscore ligature glyph names such as `f_f_i` map to their parts), 6308 (charstring subroutine limits: 106 nesting levels for Type 1, 50 nesting levels for Type 2, counted as depth), 6356 (1 MiB of subroutine bytes per glyph), 6383 (Type 1 Subrs count capped by the font data), 6367 (composite glyph depth and work caps), 6368 (bfrange mapping caps), 6369 (GSUB entry budget, unexpanded coverage ranges), 6370 (cmap subtable mapping cap), 6380 (Apple `kern` subtables), 6297 (cmap formats 8, 12, 13 skip unsorted groups and cap the group count), 6324 (`CFFParser.concatenate_matrix` uses `b1*d2`), 6360 (Type 3 `/CharProcs` ISO-8859-1 name fallback).
- **Rendering and color.** PDFBOX-6315 (cyclic optional-content `/VE` expressions are detected and evaluated as upstream), PDFBOX-5250 (patterns in a transparency group anchored to the group's space), 6077 (pattern-filled stencil masks paint the pattern and keep gaps transparent), 5074 (DeviceN falls back to the tint transform when a colorant is not white at zero tint), 5079 (CalRGB skips calibration only near D65), 6260 (Bradford adaptation of CIE whitepoints; CalGray always calibrates), 6258, 6264 (`PDColorSpace.clamp()`, cached Lab ranges, shadings clamp through their color space), 6361 (operators in nested forms and Type 3 glyphs limited per page), 6386 (cloudy borders capped at 10,000 curls).
- **Encryption and XMP.** PDFBOX-6329 (missing `/U` or `/O` raises `OSError`), 6316 (key length below 40 bits rejected; V=1 always 40 bits), 6313 (`PDEncryption.has_security_handler` no longer inverted), 6314 (SaslPrep accepts astral-plane characters), 6334 (malformed `<?xpacket end ...?>` rejected), 6378 (bag merge continues past held values), 6379 (PDF/A extension schema registers the given namespace URI -> prefix map).
- **Document model and signing.** PDFBOX-6345 (multiline auto font size uses the full content width), PDFBOX-6307 (`PDVisibleSignDesigner.use_user_space_coordinates`), PDFBOX-6318 (page-tree `/Count` updates reach every ancestor and stop on cycles), 6170 (`PDDocument.add_font_for_subsetting`), 6270, 6271 (wrapping a parsed widget or XObject no longer marks it dirty), 6274, 6275 (`get_tree_as_map()` on name and number trees), 6221 (visible-signature AcroForm `/DA` is `/Helv 0 Tf 0 g`), 6289 (`CreateSignature.sign_detached` takes a password), 6291 (hardened `SigUtils.open_url`), 6347 (name and number tree kid cycles skipped).
- **Text extraction.** PDFBOX-6340 (bead rectangles follow the cropbox and page rotation), PDFBOX-6281 (`/ActualText` replacement is kept as written, not bidi-reordered or normalized; `TextPosition.is_from_actual_text()`), 6310, 6311 (only the outermost `/ActualText` applies; nested marked content does not end it), 6338 (marked content left open is reset at each page), 6303 (`PDMarkedContent.get_struct_parent()`, set from the page or form `/StructParents`), 6255 (bad `cm` raises `OSError`; logged and skipped inside a form XObject), 6346 (article slots trimmed to the page's beads), 6353 (shared `OverlappingTextFilter`; empty text never suppressed).
- **Tools, examples and I/O.** PDFBOX-6363 (`PDFHighlighter` literal search), 6376 (`ImportFDF` leaves `/NeedAppearances` alone), 2941 (debugger asks before overwriting after appending the extension), 6387 (`setup_mixed(-1)` / `setup_mixed(0)`), 6321 (`ExportXFDF` and `ImportXFDF` exit 1 when the PDF has no form).
- **Merging.** PDFBOX-6301 (structure-tree merge offsets `/StructParent(s)` on image and form XObjects and maps `/ParentTree` references to the copies), 6276 (`merge_mark_info` OR-folds the flags), 6277, 6296, 6300 (page labels merged through `PDPageLabels`, seeded decimal page-0 range, flat `/Nums`), 6299 (merger review fixes: destination check first, highest source version in optimized mode, `/Lang` and `/ViewerPreferences` always merged), 6391 (clone-merge skips identical source/target values).
- **Splitting.** PDFBOX-6283 and follow-ups (named destinations kept, `/Dests` rebuilt per document, per-chunk `/IDTree` and `/RoleMap`, end page validated in `split()`, documents closed on failure), 6391 (shared `/K` arrays cloned once per parent and page; dropped elements remembered).
- **Upstream sync of 2026-12-30.** Everything with a PDFBOX number under **Unreleased** in the release log (3.0 branch through 3a4649a5).

### PDFBox 4.0 (trunk) alignment on this branch

- **Stateless `PDCIDFont` (PDFBOX-6175, trunk).** `PDCIDFont` no longer subclasses `PDFont` or keeps a parent; per-glyph descendant methods take the parent `PDType0Font` as a final argument, and the resource cache shares CIDFonts and font descriptors. Deviations from trunk: no per-code width memo on the shared descendant, the descriptor wrapper is built per call without a cache, the descendant is created lazily (malformed `/DescendantFonts` gives `None`), and its width setters do not clear a parent's string-width cache.
- **Compact `/W2` ranges (trunk `bcf78963`).** Range entries are kept as range records; individual entries win over ranges. New `PDCIDFont.get_vertical_displacement_ranges()`.

### Parsing and I/O

- **Loading without a password.** The empty password is tried, as upstream does; when it is rejected, pypdfbox 2.x returns the still-encrypted document with a `DeprecationWarning` instead of raising `InvalidPasswordException` (3.0 will raise).
- **No eager `initialParse`.** Objects load lazily, so a `/Root` or `/Pages` object missing from the xref is added to `get_xref_table()` on first resolve, not at load. A missing or dangling `/Root` opens with an empty synthesized catalog (0 pages) where upstream throws, and a trailer without `/Root` keeps pypdfbox's located-entries repair instead of a full rebuild.
- **Malformed xref stream is not rebuilt.** A located but malformed xref stream raises its structural error; upstream falls back to a brute-force rebuild. Unlocatable xrefs are still rebuilt.
- **Object-stream edge cases.** A `/First` smaller than the real header parses the member at the literal offset (upstream skips forward), and a truncated member resolves to null instead of a partial dictionary.
- **Malformed numbers and containers.** About eight malformed multi-dot or sign-only numbers and partial container or string framings recover to different values than upstream. Integer literals longer than `sys.get_int_max_str_digits()` raise `PDFParseError` (CPython DoS guard, no Java analogue).
- **UTF-8 BOM text strings.** `COSString.get_string` decodes a `EF BB BF` prefix as UTF-8 (PDF 2.0 and PDFBox 4.0 behavior); 3.0.8 decodes those bytes as PDFDocEncoding.
- **Predefined CMap lookup is exact-case and confined to the resources folder.** Matches the case-sensitive jar classpath on case-insensitive macOS and Windows file systems and rejects path traversal in `usecmap`.
- **Random-access buffers use one cursor.** Upstream's relative-put after absolute-get quirk in `RandomAccessReadWriteBuffer` is not reproduced; no real writer uses that interleave.
- **Filter library gaps.** DCT goes through imagecodecs/libjpeg-turbo, which pads a forged oversize SOF where Java ImageIO throws; CCITT goes through libtiff, which differs past end of data and for negative `/Columns`; an empty CCITT inline image zero-fills where upstream throws.

### COS and writing

- **Decoded data and the memory limit.** Filters decode fully in memory; the stream cache memory limit does not apply to decoded data (upstream PDFBOX-6400).
- **Repeated external signing** does not need the byte range to be reset first; upstream raises.
- **`get_objects_by_type` on in-memory documents.** With an empty xref table it scans the whole object pool; upstream returns nothing.
- **`COSObject` equality is by `(object number, generation)`.** Upstream uses Java identity; pypdfbox pools one `COSObject` per key, so resolution results are unchanged. A keyless reference (`0 0 R`, for example after `reset_imported_object_keys`) compares by identity, as upstream does.
- **Deep nesting on save.** Past 64 levels `COSWriter` switches to an explicit-stack walk with identical bytes, because Python's recursion limit is far below the Java stack.
- **Re-save object numbering.** A full save of a loaded document can compact and reuse object keys where upstream mints new numbers from the loaded `/Size`, so the trailer `/Size` can differ; the saved objects are the same.
- **Extra container accessors.** `COSArray.get_float` and `get_boolean(index)` are pypdfbox additions.
- **Saving over the source file.** `save` and `save_incremental` to the path the document was loaded from write a temp file beside it and replace the original only after the save succeeds. Upstream truncates the file it is still reading and corrupts it.

### Encryption and signing

- **Malformed `/Encrypt` fails closed.** A bad `/Perms` gives a clean `InvalidPasswordException` (or warns and opens after a valid password for an absent or short `/Perms`). An unknown `/V` is rejected up front. R6 with a too-short `/O` or `/U` is sliced leniently.
- **`OcspHelper` is stricter.** It enforces RFC 6960 responder authorization (issued by the CA, `id-kp-OCSPSigning` EKU) and CertID matching, which upstream only logs or skips; it rejects non-http(s) URLs and RSASSA-PSS responses, treats a `None` sign date as now, and `perform_request` returns raw DER.
- **Redirects in signature examples.** `SigUtils.open_url` and `OcspHelper` follow only the upstream http to https same-URL redirect; other 3xx responses fail, since urllib has no safe equivalent of Java's same-protocol redirect policy. One timeout covers connect and read.

### Fonts

- **CMap without codespace ranges.** `CMap.read_code` reads one byte; PDFBox raises (PDFBOX-6435). `PDType0Font.read_code` raises as upstream.
- **Unencodable text is substituted, not rejected (permanent, user decision).** `PDFont.encode` writes `?` (simple fonts) or CID 0 (`.notdef`, Type 0) and `get_string_width` returns a number where upstream throws `IllegalArgumentException`; the Type 0 GSUB path logs a warning instead of `IllegalStateException`. These lenient `.notdef` results are not cached. `TextToPDF` inherits the substitution.
- **`show_text` input superset.** `show_text` and `show_text_with_positioning` also accept pre-encoded `bytes` (written as-is, no subset tracking), and positioning arrays accept `int` adjustments.
- **Bundled substitutes are Arimo, Tinos and Cousine (Apache 2.0) instead of Liberation (OFL 1.1).** Same metrics and ASCII widths, but PostScript names differ (`Arimo-Regular`) and about 30 non-ASCII code points Liberation covered render as `.notdef`.
- **No system CID font scanner.** The default `FontMapper` has no on-disk CID scanner, so a non-embedded CID font falls back to the bundled last-resort font instead of a host font. `get_true_type_font()` and `get_cff_font()` still return only the embedded program, a bare descendant without a parent Type 0 font gets no substitute, and `PDCIDFontType0.get_height` takes a CID.
- **`PDType1Font.get_width_from_font` uses the bundled AFM for non-embedded fonts.** Upstream reads the host substitute program (for example 666.99 for `A`); pypdfbox returns the AFM integer (667), or 0 when the AFM lacks the glyph. Host-dependent substitute loading stays in the renderer.
- **`Standard14Fonts` name lookup is a case-insensitive superset.** It accepts 21 extra aliases (`TimesNewRomanPS*`, `Arial-Bold`, `-MT` forms); every name upstream knows maps to the same font.
- **fontTools-backed parsing (library-first).** GSUB is decoded by fontTools (single-substitution formats folded, no byte-offset sanity checks); glyph names come from fontTools instead of `GID+N`; `glyf`, Type 1 and Type 2 charstrings are decoded strictly where FontBox zero-pads or tolerates (minor flex and endchar geometry differences); a DSIG-shifted TTC header is tolerated where FontBox throws; an over-long `name` string is skipped. `TTFSubsetter` drops out-of-range glyph ids instead of throwing.
- **Lenient font construction.** A Type 0 font with a missing or malformed `/DescendantFonts`, descendant `/Subtype` or `/Encoding` constructs with a null descendant or no CMap; malformed `/W2` or one-element `/DW2` contributes no vertical metrics; a garbage Type 3 char proc has width 0.0; `PDFontSetting.get_font_size` returns 0.0 for a short `/Font` array; CFF Format 0 FDSelect returns 0 for a negative GID; CID-keyed CFF synthesizes a name in `getNameForGID`; an AFM ligature without a trailing semicolon parses. Upstream throws in each case.
- **TrueType hinting adaptations.** 64-bit intermediates are exact Python ints (32-bit results still wrap); `HintingException` subclasses `RuntimeError` and is also raised where upstream hits `ArrayIndexOutOfBoundsException`; composite nesting is capped at 64 levels; glyph data fontTools cannot decode falls back to the raw outline.
- **Width cache reset.** The `PDCIDFont` width cache is cleared by pypdfbox's `set_w`, `set_dw`, `read_widths` and `clear_widths_cache` setters. The descendant holds no parent (PDFBOX-6175), so a parent Type 0 font's string-width cache is not cleared. The width memo is keyed by CID, not by code as in trunk, so a descendant shared by parents with different CMaps gives each parent its own widths.
- **TTF source ownership.** `TTFParser.parse(RandomAccessRead)` leaves the source open; upstream closes it after parsing and, since PDFBOX-6358, also when reading fails.
- **Font limits adapted to fontTools.** A GSUB table over the entry budget is treated as empty (upstream keeps it and caps what it extracts, so its script tags survive). The fontTools `Type1Font.from_bytes` path caps `array` sizes at the whole font's length, not the binary segment's. A composite chain deeper than Python's recursion limit makes the fontTools coordinate path raise `TTLibError` instead of truncating (drawing truncates like upstream).

### Text extraction

- **`TextPosition.font_size` is the rendered (Y-scaled) size.** Upstream's `getFontSize()` is the raw `Tf` operand; pypdfbox keeps that in `tf_font_size`, and `get_font_size_in_pt()` matches upstream's X-scaled size.
- **`set_should_flip_axes` mode.** A pypdfbox-only stripper mode that regroups glyphs into runs with the old formatter; there is no upstream counterpart.
- **`PDFTextStripperByArea` leniency.** `get_text_for_region` of an unknown region returns `""` (upstream NPE), and a negative-size region rectangle is normalized.
- **Python string splitting.** `split_on_space("   ")` and `tokenize_on_space("   ")` return Python `re.split` shapes (`["", "", "", ""]`) rather than Java's trimmed results.

### Content streams and rendering

- **Unknown `/Usage` state names.** An unknown `/ViewState`, `/PrintState` or `/ExportState` name counts as not OFF, so the content stays visible; upstream throws.
- **No pixel-exact rendering parity.** Pillow plus a skia-backed rasterizer replaces Java2D, so anti-aliased edges differ and upstream TIFF/PNG reference comparisons are not ported; parity is checked structurally.
- **Explicit D65 color math instead of the JVM CMM.** CIE (CalGray, CalRGB, Lab) XYZ to sRGB uses the IEC 61966-2-1 D65 matrix and adapts whitepoints to D65 (upstream adapts to the D50 PCS of `java.awt`); DeviceCMYK, Separation and DeviceN also use deterministic math. Results can differ by tens of 8-bit levels.
- **Small compositing and resampling differences.** Multiply and ColorBurn over an opaque backdrop can differ by 1/255; stencil masks scale with nearest or bicubic resampling instead of Java's area averaging.
- **Image scaling hook.** `PDFRenderer.get_scaled_image` defaults to nearest or bicubic, not to upstream's smooth scaling. `Line.clip` intersects the segment with the bounds in every direction; upstream only fits lines that go up and to the right.
- **Permissive color-space factory.** `PDColorSpace.create` and `PDResources.get_color_space` return `None` (or construct lazily and fail on use) for malformed, unknown or null specs where upstream throws `IOException` or `MissingResourceException`; short names `G`, `RGB`, `CMYK` resolve in the bare factory; Separation and DeviceN check the array length and the kind of alternate at construction, but tints and alternates given as dictionaries lazily; DeviceN colorants that are special color spaces other than Separation are skipped (upstream raises); Lab and Cal spaces default short or non-numeric `/WhitePoint`, `/BlackPoint`, `/Gamma`, `/Range` instead of throwing; `PDPattern` reports 0 components instead of `UnsupportedOperationException`. DeviceN's PDFBOX-5074 check also accepts non-Separation colorant spaces.
- **Images tolerate a bad color space.** `PDImageXObject.get_color_space()` returns `None` for an absent or unknown `/ColorSpace` and accepts inline abbreviations on XObjects, so decoding degrades to a best-effort raster.
- **Lenient functions.** `PDFunction.create(None)` returns `None`; Type 4 parses its PostScript lazily at eval; Type 0 reads samples lazily (a huge `/Size` evaluates to 0.0 instead of exhausting memory) and rejects `/BitsPerSample` above 32; non-numeric arrays coerce to 0.0 through `to_float_array`; a missing `/Domain` counts as 0 inputs.
- **Shading and pattern accessors.** `PDShading.get_function()` returns the raw `COSArray` for an array `/Function` (upstream throws; use `get_functions_array()`); a tiling pattern with a short `/BBox` returns `None`, and `set_matrix(None)` clears the entry.
- **Engine defaults.** `PDFStreamEngine` processes color operators by default (upstream `false` outside a stream run), and `TD` sets the leading directly when no `TL` processor is registered.

### Document model and forms

- **`PDNumberTreeNode.get_numbers()` flattens kids.** A node without its own `/Nums` returns the sorted union of its kids' `/Nums` (upstream returns null); `build_parent_tree` and `merge` rely on it for split trees. `/Kids` cycles are skipped.
- **Upstream bugs not reproduced.** `PDMarkInfo.set_suspect` writes the given value (3.0.8 always writes false; fixed upstream for 3.0.9), and `PDWindowsLaunchParams.set_operation` writes `/O` (upstream writes `/D`, so its getter never sees the value).
- **`PDEmbeddedFile` checksum is `bytes`.** `get_check_sum` / `set_check_sum` use the binary MD5; the upstream string form is `get_check_sum_string` / `set_check_sum_string`. The `*_mac_resource_fork` stream helpers are additions.
- **Typed wrappers instead of raw maps.** `PDStructureTreeRoot.get_class_map()` returns a `PDStructureClassMap` or `None` (upstream: a never-null `Map`); `PDJavascriptNameTreeNode` values are the `/JS` source `str` rather than `PDActionJavaScript`; six extra name-tree subclasses (URLS, IDS, Pages, Templates, Renditions, AlternatePresentations) have no upstream class.
- **Annotation and field superset.** `create_annotation` returns typed classes for Movie, PrinterMark, Watermark, 3D and TrapNet (upstream `PDAnnotationUnknown`); a field with `/T` but no `/FT` becomes a `PDFieldStub` (upstream `null`); a name-valued choice `/V` is accepted; `get_field_flags` returns 0 for a non-integer `/Ff`, and `/Ff` is not narrowed to 32 bits.
- **Appearance generation.** A zero or negative `/DA` font size auto-sizes (a widget too small for any text gets 4 pt where upstream writes a zero or negative size), colors are written as `g`/`rg`/`k` instead of `cs ... sc`, and Highlight appearances are inlined (`gs rg ... f`) rather than wrapped in a transparency-group XObject.
- **`PDAcroForm.flatten()` of all fields removes `/AcroForm` from the catalog.** Upstream keeps the (now empty) form dictionary and only drops `/XFA` and, without signatures, `/SigFlags`.
- **Tree leniency.** `PDNumberTreeNode.get_numbers` recurses through `/Kids` (upstream returns null on an intermediate node); kids missing `/Limits` and malformed `/Limits` fall through or return `None` where upstream stops or throws.
- **Page tree negative indexes.** `PDPageTree[-1]` and `PDDocument.get_page(-1)` count from the end; upstream throws.
- **Graceful `None` instead of exceptions.** Short destination arrays return `None` coordinates; `get_base_state()` tolerates an unknown `/BaseState` (`get_base_state_enum()` is the strict form); `get_output_intents` skips non-dictionary entries; FDF `/V` arrays containing names are coerced; attribute `get_headers` decodes the strings `set_headers` writes (upstream throws `ClassCastException`); `get_dests` on a catalog-less wrapper returns `None`; thread beads with null `/N` or `/V` return `None`, and `append_bead` repairs a missing `/N`; `PDSoftMask.get_group` accepts caller-built bare streams and dictionaries.
- **Enrichment getters with no upstream counterpart.** Viewer preferences `get_num_copies`, `get_print_page_range`, `get_enforce`, `PickTrayByPDFSize`; `/MK` `get_text_position`, `get_icon_fit` and `PDIconFit`; widget `get_parent()`; `PDOutputIntent.get_subtype` and the strict `get_dest_output_profile`.

### XMP

- **PDF/A extension properties untyped.** Custom-namespace properties declared in a PDF/A extension are stored as plain values, not typed `DateType` / `DefinedStructuredType` fields.
- **Struct namespaces declared.** `XmpSerializer` declares the namespace of structured-type fields (`stRef`, `stEvt`, `stVer`, `stJob`, `xmpGImg`, ...) on `rdf:RDF`; xmpbox 3.0.8 leaves these prefixes unbound, so its own parser rejects its output.
- **Unknown structure fields.** Strict mode ignores unknown fields written as elements directly in a top-level structure; PDFBox raises. Lenient mode keeps nested fields of an undefined namespace as text; PDFBox raises.
- **Subset parser without `TypeMapping`.** Unknown schemas and unknown properties are kept instead of raising `NoSchema` or `InvalidType`; values are not type-checked; duplicate properties are last-write-wins; the `<?xpacket?>` envelope (start and end) is optional; cardinality mismatches report different error types; a whitespace-only simple value reads back as `""`.

### Merging and splitting

- **Merge helpers kept.** `get_id_tree_as_map` and `get_number_tree_as_map` are kept although upstream removed them.
- **`Splitter` cross-chunk destinations.** `set_cross_chunk_destination_resolver` is an opt-in extension (off by default).

### Tools and examples

- **`PrintPDF` spooler path.** `-hinting` and `-subsampling` do not affect printing through the OS spooler, which sends the original file bytes.

### Platform and packaging

- **Python exceptions and messages.** Java exceptions map to Python ones (`IOException` to `OSError` or `PDFParseError`, `IllegalArgumentException` to `ValueError`, unsupported operations to `NotImplementedError`), and messages that embed a class name use the short Python name (`COSDictionary`, not `org.apache.pdfbox.cos.COSDictionary`).

## Release log

Changes since 1.0.0, the first release after the initial port. Newest first.
Full notes for each release are on
[GitHub Releases](https://github.com/mehdyhaghy/pypdfbox/releases); the
porting history before 1.0.0 is in git history.

### Unreleased (pypdfbox 3.0.0, on the `pdfbox-4.0` branch)

- **Breaking, PDFBox 4.0 alignment (PDFBOX-6175):** `PDCIDFont` is a stateless, shareable descendant. Removed `PDCIDFont.get_parent()`, `get_name()` (use `get_base_font()`) and the inherited `PDFont` methods; per-glyph methods (`code_to_cid`, `code_to_gid`, `get_width`, `get_path`, `has_glyph`, `encode`, ...) take the parent font as a final argument; constructors take `resource_cache` instead of a parent; `PDResourceCache` gains CIDFont and font-descriptor caching.
- **Breaking, upstream parity:** optimized-mode `PDFMergerUtility` copies only pages (crop box, media box, rotation and resources set on each page, highest source version) and no longer merges document information, metadata or the AcroForm, nor rejects dynamic XFA sources.
- **Breaking, upstream parity:** `Splitter.split()` raises when a chunk's structure-tree clone, destination fix-up or named-destination fix-up fails, after closing the documents it created; a malformed `/Names /Dests` tree aborts the split.
- `/W2` CID ranges are stored compactly (trunk `bcf78963`).
- **Breaking, upstream parity:** `FDFAnnotationFreeText.get_rotation()` returns the `/Rotate` value as an `int`, 0 when absent (PDFBOX-6321, trunk `07ff8273`); 2.x returns a string, which is always `None` for the integer `set_rotation` writes.
- **Breaking, upstream parity:** `SecurityHandlerFactory.register_handler()` raises `RuntimeError` for an already registered protection policy (PDFBOX-6321); 2.x only warns.
- **Breaking, upstream parity:** `XMPMetadata.create_and_add_pdfa_extension_schema_with_ns()` takes only upstream's namespace-URI-to-prefix map (PDFBOX-6379); the 2.x prefix-to-URI fallback is gone.
- **Breaking, upstream parity:** removed `CoverageTableFormat2.get_range_records_as_array()` (PDFBOX-6369); use `get_glyph_array()`.
- **Breaking, upstream parity:** `PDPageTree.remove` raises `ValueError` for an orphan page (no `/Parent`) or a parent without `/Kids` (PDFBOX-6318); 2.x only warns.
- **Breaking, upstream parity:** `/Encrypt /Length 0` raises `OSError("Invalid encryption dictionary length: 0")` (PDFBOX-6316); 2.x falls back with a warning.
- **Breaking, upstream parity:** removed `PDIndexed.get_hival()` and `set_hival()`. PDFBox keeps `getHival()` private and has no `setHival`; hival is fixed at construction (`PDIndexed.create` or the array).
- **Breaking, upstream parity:** `DomXmpParser` raises `XmpParsingException` (`NoValueType` / `RequiredProperty`) on invalid PDF/A extension declarations in lenient mode too, and strict mode raises `RequiredProperty` on a schema without a `pdfaSchema:property` Seq (such as one written by `PDFAExtensionSchema.add_extension_schema`); 2.x warns with a `DeprecationWarning`.
- **Breaking, upstream parity:** `PDEncryption.get_perms()` returns the raw `/Perms` bytes; 2.x pads or truncates them to 16. As upstream, `/UE` and `/OE` are still read as 32 bytes (`get_user_encryption_key()` / `get_owner_encryption_key()`), while `compute_encrypted_key_rev56()` given a partial block raises.

### 2.8.0 (2026-12-30)

- **Encryption defaults to AES-256** when no key length is set, for password and certificate policies (PDFBOX-6397). It was 40-bit RC4, which is not secure. Readers without AES-256 support (before Acrobat X) can't open such files; call `set_encryption_key_length(128)` for them. Explicit key lengths behave as before.
- Encryption: passwords given as `str` are encoded for the encryption revision, and `/Perms` is checked against `/P`; on a mismatch only the permissions in both apply (PDFBOX-6394, 6442, 5660). `PDDocument.protect` installs the security handler.
- Encryption: documents encrypted with a certificate can be opened. `PDDocument.load` and `Loader.load_pdf` take `key_store` (PKCS#12) and `alias`, and `pypdfbox decrypt -keyStore` works. The RC2 recipient envelopes that PDFBox writes are supported, and AES-128 files from Acrobat are deciphered correctly. `PublicKeySecurityHandler` and `StandardSecurityHandler` raise `OSError` instead of `ValueError`, `TypeError` or `UnsupportedAlgorithm` when they can't decrypt, as PDFBox does.
- Parsing: a raw CR or CRLF inside a literal string is read as LF (PDFBOX-6337). Rebuilding a damaged file keeps its encryption and uses the newest trailer (PDFBOX-6396).
- Filters and streams: LZW streams that continue after the code table is full decode correctly, and `COSStream.create_view` accepts a filter list (PDFBOX-6400). Filter arrays may contain indirect names, and `PDStream.get_filters` and `get_file_filters` return only names (PDFBOX-6321). Malformed page content streams are skipped with a warning instead of raising (PDFBOX-6412).
- I/O: rewinding works on streams that return short reads (PDFBOX-6412, 6413). `SequenceRandomAccessRead.close` closes all readers, then raises the first error (PDFBOX-6321).
- Functions: the type 4 `lt` operator compares in double precision (PDFBOX-6331). `PDFunctionType0.get_size` returns an empty array instead of `None`, and a sample grid with an empty dimension evaluates as zeros instead of raising. A type 3 function without `/Domain` uses 0 to 0.
- Malformed numbers: a non-numeric bound in a `PDRange`, a type 3 `/Encode` or a mesh shading `/Decode` reads as 0 instead of raising or being ignored.
- Saving: an incremental save fills only the signature added with `add_signature`; other unsigned placeholders no longer block it (PDFBOX-5660). `set_document_id` is used for new `/ID` values, so repeated external signing gives the same digest.
- XMP: structured properties are written with `rdf:parseType="Resource"` on the property itself, and nested structures keep their own namespace (PDFBOX-6381, 6426, 6428).
- XMP: nested structures and structure fields written as attributes are read (PDFBOX-6427, 6447, 6448). As in PDFBox, strict parsing (the default) now raises on an undefined field written as an attribute, such as the `stRef:originalDocumentID` that Photoshop writes, and on text where an array is expected. Lenient parsing keeps both as text.
- XMP dates: offsets such as `-05'30'` are accepted and the sign applies to the minutes (PDFBOX-6418).
- Fonts: accented glyphs in CFF fonts are drawn (they were empty in `get_path`), and a base or accent that is itself an accented glyph is skipped (PDFBOX-6377). A TrueType font with damaged glyph data is rejected on load so that a substitute is used; the `name` and `kern` tables are checked against their size (PDFBOX-6392, 6398). Invalid subroutine calls, negative Type 1 charstring lengths and an empty Type 1 header raise `OSError` (PDFBOX-6415, 6416, 6437). A bfrange array with an element that is not a string is ignored (PDFBOX-6438). An empty bfchar or bfrange target has no Unicode value; it was U+0000.
- Fonts: characters outside the BMP are encoded correctly with predefined UTF-16 CMaps (PDFBOX-6419). `PDType0Font.read_code` raises `OSError` if the encoding CMap has no codespace range (PDFBOX-6435). Cousine, Arimo and Tinos are used as Standard 14 substitutes (PDFBOX-6403). `PDType0Font.load*` returns the subclass it is called on (PDFBOX-6306). In `/W2`, a single CID wins over a range, and the first matching range wins (PDFBOX-6319).
- Forms: setting field values repeatedly no longer parses the default font each time (PDFBOX-6404).
- Color spaces: ones that refer to themselves or to each other raise `OSError` instead of recursing or returning `None`. Forbidden nested and default color spaces, and Indexed, Separation and DeviceN arrays that are too short, are rejected (PDFBOX-6411, 6421). `DefaultGray`, `DefaultRGB` and `DefaultCMYK` also apply to images, named alternate and base color spaces are resolved, and the `was_default` argument is ignored (PDFBOX-6421). Invalid `/WhitePoint` and `/BlackPoint` arrays use the default (PDFBOX-6422). A Lab space without its dictionary gets an empty one.
- Images: inline images that decode to far more data than their size needs are skipped, and images that will not be painted are not decoded (PDFBOX-6409). Images larger than 1 GB when decoded are rejected (PDFBOX-6410).
- Rendering: a shading pattern without a shading paints nothing (PDFBOX-6420). Uncolored tiling patterns ignore color operators and images other than stencil masks. Override `PDFRenderer.get_scaled_image` to replace the downscaling of images (PDFBOX-6432). Degenerate shading triangles with huge coordinates no longer rasterize the whole line (PDFBOX-6407), and the tiling paint cache recognizes equal colors (PDFBOX-6393). `PDFontSetting` defaults to font size 1 (PDFBOX-6443).
- Merging: merged tagged pages no longer get an empty `/Annots` array. `PDFMergerUtility` and `Overlay` no longer lose the page content of encrypted sources; the streams were copied while still encrypted.
- Splitting: `PageExtractor` returns an empty document for any range that covers no page (PDFBOX-6321). `Splitter` keeps `/IRT` between annotations of the same page and removes it otherwise (PDFBOX-6283).
- Text extraction: beads are ignored on pages with more than 1000 of them (PDFBOX-6364).
- `FDFField.get_value` skips array entries that are not strings, and `PDSoftMask.get_transfer_function_typed` accepts a type 4 function without a stream.
- `PDJavascriptNameTreeNode` returns `None` for entries that are not JavaScript actions (PDFBOX-6440).
- Tools: `merge`, `split`, `overlay` and FDF/XFDF import keep the encryption and permissions of encrypted input, and accept `-password` and `-ownerPassword`. `decrypt`, `decode`, `writedecodedstream` and `decompress` need the owner password; `decrypt` returns 1 for a file that is not encrypted. The print, image and form export tools check the document permissions (PDFBOX-6395).
- Debugger: asks for the password of a protected file, and Save As no longer removes encryption without asking (PDFBOX-6395).
- Signing: added `PDSignature.is_byte_range_valid()` and `covers_whole_document()`. `SignatureOptions` closes a replaced visual signature, and its source when parsing fails (PDFBOX-5660). The `CreateSignature` example reserves enough space for long certificate chains with external signing (PDFBOX-6423).
- Annotations: generated appearances write a color with equal red, green and blue as gray. Added `PDAnnotationProjection`. `PDAnnotationRedact` is renamed to `PDAnnotationRedaction`; the old name still works but is deprecated (PDFBOX-4884, 6258, 6451).

### 2.7.0 (2026-12-06)

- Fonts: `/W` ranges (`c1 c2 w`) are no longer expanded per CID (PDFBOX-6319). A malformed range up to 2^31 no longer exhausts memory. Single-CID widths now win over a covering range, and the first matching range wins. `get_widths()` keeps returning a CID-to-width map but leaves out ranges of more than 65,536 CIDs.
- Fonts: `Type2CharStringParser` reads the 16.16 fixed-point operand as 1/65536 units, not 1/65535 (PDFBOX-6344). Glyph rendering already went through fontTools and is unchanged.
- Text extraction: thread-bead rectangles are mapped into the glyph frame using the cropbox and the page rotation, so articles are split correctly on rotated or cropped pages (PDFBOX-6340).
- Debugger: the page pane's cursor y coordinate at 180 degrees adds the cropbox offset (PDFBOX-2941).
- Forms: a `/DA` font size of 0 is now sized like upstream `calculateFontSize` for text fields, combo boxes and list boxes, including PDFBOX-6345. Multiline text shrinks from 12 down to 4 pt until the wrapped value fits, instead of always using 12 pt in tall fields. Single-line text fits both the value's width and the field height, so a tall field can get more than 12 pt and a long value less than 4 pt. List boxes size an empty value like upstream, so the font fits the full content height (a 60 pt tall list box gets about 60 pt). Padding follows the border width and the rotated bbox. Sizes match PDFBox 3.0.8 on a 288-case grid, apart from the case below.
- Parsing: an object stream is read only once (PDFBOX-6388). An object the xref assigns to a stream that does not hold it resolves to null without decoding the stream again, and a stream that fails to parse is logged once; later members resolve to null, also in strict mode after the first error.
- Parsing: xref repair searches the file for xref tables and streams only once per parser, and each recovered offset is used only once (PDFBOX-6390). A long chain of broken `/Prev` offsets no longer rescans the file for every link.
- Splitting: shared structure-tree arrays are cloned once per destination parent and page, and elements dropped from a split document are not walked again (PDFBOX-6391). A source array referenced twice under the same parent now gives one shared clone; an array that contains itself no longer recurses forever.
- Merging: `PDFCloneUtility.clone_merge` skips a value that is the same object in source and target, as upstream does, instead of merging an array into itself (PDFBOX-6391).
- I/O: `SequenceRandomAccessRead.close()` closes every reader even if one fails, logging failures instead of raising (PDFBOX-6321).
- I/O: `RandomAccessReadView.rewind()` raises `OSError` when the rewind would go before the start of the view (PDFBOX-6321).
- Filters: ASCIIHexDecode treats an invalid hex digit as 0 instead of -1, so `4Z` decodes to `0x40` (PDFBOX-6321).
- COS: `COSArray.to_cos_name_string_list()` and `to_cos_string_string_list()` skip entries of other types instead of returning `None` for them, so `PDSeedValue.get_sub_filter` / `get_reasons` and `PDSignatureLock.get_fields` return the matching entries of a mixed array (PDFBOX-6321).
- Fonts: `ToUnicodeWriter.allow_destination_range()` also requires the next string to be a single code point (PDFBOX-6321).
- Encryption: registering a protection policy twice in `SecurityHandlerFactory` emits a `DeprecationWarning` (upstream raises; 3.0 will) (PDFBOX-6321).
- Signing: `SignatureOptions.close()` closes both the visual signature and the source even if the first fails, then re-raises the first error (PDFBOX-6321).
- Merging: `/PageMode` merges by effective mode: a destination with no mode, `UseNone` or an unknown name takes the source's mode unless that is `UseNone` or unknown (PDFBOX-6321).
- Splitting: `PageExtractor.extract()` returns an empty document when the start page is past the last page, instead of raising `ValueError` (PDFBOX-6321).
- Tools: `ImportXFDF` prints an error and exits with status 1 when the PDF has no form; `ExportXFDF` returns 1 in that case (PDFBOX-6321).
- XMP: `add_unqualified_sequence_value` callers (`XMPMediaManagementSchema.add_versions()`, Tiff, Exif, PagedText) create an `rdf:Seq` instead of an `rdf:Bag` (PDFBOX-6321).
- Parsing: inline image data that ends without `EI` keeps its last two bytes (PDFBOX-6351). As upstream, data shorter than two bytes is padded with 0xFF for the missing bytes.
- Text extraction: a page gets only the article slots its own thread beads need, so a page after a page with more beads no longer starts with extra empty articles (PDFBOX-6346).
- Text extraction: `PDFMarkedContentExtractor` uses the same overlapping-text filter as `PDFTextStripper` (new `OverlappingTextFilter`), a range query per glyph instead of a scan of every earlier glyph. Text with an empty Unicode value is never suppressed as a duplicate, in the stripper, the area stripper and the extractor (PDFBOX-6353).
- Fonts: a Type 3 glyph whose name was read from non-UTF-8 bytes is found in `/CharProcs` through its ISO-8859-1 bytes (PDFBOX-6360).
- Examples: `PDFHighlighter` matches the search words as literal text, case-insensitive, so `C++` or `a.c` no longer act as regular expressions (PDFBOX-6363).
- I/O: `SequenceRandomAccessRead.read_into` stops at a reader that ends early instead of adding -1 to the count (PDFBOX-6374).
- I/O: `MemoryUsageSetting.setup_mixed(-1)` returns a main-memory-only setting and `setup_mixed(0)` a temp-file-only setting, as documented upstream (PDFBOX-6387).
- Tools: `ImportFDF` no longer sets `/NeedAppearances true`; the imported values get their appearance streams while importing (PDFBOX-6376).
- XMP: `XMPSchema.merge_complex_property` skips a value both schemas hold and keeps merging (PDFBOX-6378). `XMPMetadata.create_and_add_pdfa_extension_schema_with_ns` takes upstream's namespace-URI-to-prefix map and registers every entry; a prefix-to-URI map (the pypdfbox 2.6 shape) still works with a `DeprecationWarning` (PDFBOX-6379).
- Debugger: saving asks before overwriting when adding the file extension names an existing file (PDFBOX-2941).
- Rendering and text extraction: the operators run per page in streams nested deeper than a form or Type 3 glyph called from the page are limited to max(10,000,000, 100 x the operators above them), and the remaining nested streams are skipped with an error (PDFBOX-6361). The renderer also skips Type 3 glyphs nested deeper than 50 levels, as upstream does.
- Functions: type 4 functions raise `OSError` when the stack exceeds 1000 entries, procedures nest deeper than 100 levels, or more than 10 x the program's instruction count is executed (PDFBOX-6362).
- Functions: type 0 `get_samples()` and `decode_sample_grid()` hold only the samples in the stream, not all that `/Size` declares. Missing or partly present samples read as 0, and `get_sample(index)` was added (PDFBOX-6385).
- Filters: the predictor row length is computed without Java `int` overflow, and non-positive `/Colors`, `/BitsPerComponent` or `/Columns` give 0. Huge or negative parameters are now rejected instead of wrapping to a small row (PDFBOX-6384).
- Annotations: cloudy borders that would need more than 10,000 curls get a plain border (PDFBOX-6386).
- Document model: name and number tree `get_kids()` / `get_tree_as_map()` skip a `/Kids` cycle with a warning, and `set_kids` no longer hangs on a node made its own kid (PDFBOX-6347).
- Fonts: Type 1 and Type 2 charstrings stop with an error when the subroutines of one glyph exceed 1 MiB (PDFBOX-6356).
- Fonts: Type 2 subroutine nesting counts depth instead of every call, and the limit drops from 150 to 50 levels as upstream, so glyphs that call many subroutines one after another draw again, e.g. STIXGeneral uni2591 and uni2593 (PDFBOX-6308).
- Fonts: a Type 1 font's Subrs array is capped at the length of the font data instead of preallocating the declared count (PDFBOX-6383).
- Fonts: composite TrueType glyphs are drawn at most `min(maxp.maxComponentDepth, 16)` levels deep and with at most 65535 components and points, so crafted fonts no longer take exponential time or overflow the stack (PDFBOX-6367).
- Fonts: CMap bfrange entries map at most 65536 codes each and 262144 in total per CMap, and single-byte codes no longer wrap from 0xFF to 0x00 (PDFBOX-6368).
- Fonts: GSUB tables that would create far more entries than their size allows are treated as empty before fontTools decodes them, format 2 coverage ranges are no longer expanded, and extracted substitutions are capped (PDFBOX-6369). `CoverageTableFormat2.get_range_records_as_array()` is deprecated (removed in 3.0).
- Fonts: cmap subtables stop at 1114112 mappings; overlapping subtables are read by the ported readers instead of fontTools (PDFBOX-6370).
- Fonts: Apple `kern` subtables are recognized by the version 0x00010000 and consumed up to the next subtable (PDFBOX-6380).
- Document model: number and name tree lookups (`get_numbers`, `get_value`, `flatten`, `get_number_of_values`, `merge`) and `PDFMergerUtility.get_number_tree_as_map` / `get_id_tree_as_map` skip a `/Kids` cycle with a warning instead of recursing forever (PDFBOX-6347 follow-up).
- XMP: arrays of structured values (`xmpMM:Versions`, `xmpMM:History`, `xmpMM:Manifest`, `xmpBJ:JobRef`, `xmp:Thumbnails`, `xmpTPg:Fonts`, `xmpTPg:Colorants`) no longer serialize as an empty `rdf:Bag`; they are written as upstream does (`rdf:Seq`/`Bag`/`Alt` of `rdf:li rdf:parseType="Resource"`) and parse back into typed values. `DomXmpParser` also reads a single structured property written as `<prop><rdf:li rdf:parseType="Resource">` (for example `xmpMM:DerivedFrom`).
- Fonts: `PDType0Font`, `PDTrueTypeFont` and the TrueType embedders read the `cmap` with the PDFBOX-6370 mapping limit too, so a crafted cmap no longer stalls fontTools `getBestCmap` or glyph naming for fonts whose `post` table has no glyph names.
- Rendering: a tiling pattern with a negative `/XStep` or `/YStep` paints the lattice as PDFBox does (unmirrored cell, shifted one device pixel along the negative axis) instead of leaving the fill blank.
- Rendering: a text clip (Tr 4-7) whose glyph outlines have zero area clips out everything after `ET`, as PDFBox does, instead of leaving the clip unchanged.
- Text extraction: a `cm` whose product overflows (NaN or infinity) raises `OSError` instead of `ValueError` (PDFBOX-6255). Inside a form XObject the error is logged and the rest of the form is skipped, as upstream's `Do` handling does; text shown earlier in the form is kept.
- XMP: `pdfaExtension:schemas` serializes as a Bag of `pdfaSchema` structures with nested `pdfaSchema:property` / `pdfaSchema:valueType` / `pdfaType:field` Seqs, matching xmpbox, and `DomXmpParser` reads them back into typed `PDFASchemaType` / `PDFAPropertyType` / `PDFATypeType` / `PDFAFieldType` entries.
- XMP: strict `DomXmpParser` accepts properties declared in the packet's `pdfaExtension:schemas` (e.g. `pdf:Trapped`), as xmpbox does.
- XMP: `PDFAExtensionSchema.get_extension_schemas()` summarizes typed entries and skips unrecognized ones instead of returning an empty list.
- Fonts: `TTFParser.parse_table_headers` reads only the PostScript name, family and sub-family records of the `name` table (language 0 or en-US), like upstream's `NamingTable.readHeaders`, so a broken record it skips no longer fails the headers-only read.
- Fonts: the fontTools subsetter (`TTFSubsetter`, `TrueTypeEmbedder.subset`) and the fonts loaded by `FSFontInfo` and `FileSystemFontProvider` read the `cmap` with the PDFBOX-6370 mapping limit, so a crafted cmap no longer stalls subsetting.
- Parsing: the highest xref object number is recorded after loading the xref table (classic, stream and rebuilt), as upstream does. `COSDocument.get_objects_by_type` no longer counts unresolved references to free xref slots; its second pass covers only keys added to the xref table during the scan.
- Parsing: `COSDocument.get_object_from_pool()` for a key the xref does not list resolves through the parser, as upstream does: in lenient mode the object is brute-forced from the file instead of resolving to `None`. In-memory documents and strict parses are unchanged.
- Encryption: loading with a password derives the file key once. The parser prepares the security handler after reading the xref (upstream `prepareDecryption`) and hands it to the document, so `get_encryption().get_security_handler()` is the parser's handler. New `PDFParser.get_encryption()`.
- Color: `PDIndexed.get_hival()` and `set_hival()` are deprecated and will be removed in 3.0 (PDFBox keeps `getHival()` private and has no `setHival`); internal code uses the new private `_get_hival()`.
- Logical structure: `Revisions.get_object()` (and `get_object_at()`, iteration, `remove_at()`) returns the value as added, e.g. the typed `PDAttributeObject` from `PDStructureElement.get_attributes()`, instead of its `COSDictionary`, matching PDFBox.
- XMP: `PdfaExtensionHelper.populate_schema_mapping()` is implemented: it validates PDF/A extension schema declarations (`RequiredProperty`, `NoValueType`, `InvalidPrefix`) and registers custom namespaces, property types and defined value types in the metadata's `TypeMapping`. Its default is now `strict_parsing=True`, as in PDFBox.
- XMP: strict `DomXmpParser` (the default) rejects invalid PDF/A extension declarations (`NoValueType` / `RequiredProperty`) and undeclared fields of defined structured types (`NoType`), as PDFBox does, so `PDFAFlavour.from_document` returns `None` for such packets. Lenient mode keeps accepting the former with a `DeprecationWarning`.
- Rendering: a zero or negative `Tf` font size (or ExtGState `/Font` size) is no longer skipped. Negative sizes render mirrored text and zero draws degenerate glyphs, as in PDFBox.
- Rendering: a text clip collected under `Tr` 4-7 is applied at `ET` only if the rendering mode at `ET` is still a clip mode, as in PDFBox `endTextClip`.
- Rendering: color bytes are quantized like Java. Fill and stroke colors round half up in single precision (`java.awt.Color`); shading colors, the image transfer function and inline-image color-space conversion truncate (`(int)(v*255)`); alpha, soft-mask and blend outputs round half up. Some colors shift by one step, for example gray 0.7 is now 179 and a 0.5 shading is now 127.
- **Fix:** an incremental save of an encrypted document encrypts the appended strings and streams with the document's key; before, they were written in the clear and failed to load ("AES initialization vector not fully read", garbled RC4). Signature `/Contents` stays unencrypted (PDFBOX-6289).
- Writing: a compressed save lists the xref stream's own object in its cross-reference data, so `/Size` is the xref stream's number + 1 (PDFBOX-6176, as in 3.0.8).
- Writing: a full save sets the document's highest xref object number to the last number it used, and new objects are numbered from it, so objects added before a later save get fresh numbers. A compressed save keeps the numbers it gave to new objects on re-save, as upstream does.
- Writing: replacing the data of a loaded encrypted stream (`set_data`, `set_raw_data`, `create_output_stream`) no longer makes a later save try to decrypt the new plaintext.
- Parsing: an object referenced before the cross-reference was read (for example from a catalog that is the file's first object) resolves through the brute-force object-stream search after a lenient xref rebuild, as in PDFBox. Text extraction from such a file no longer returns an empty page.
- XMP: `PDFAExtensionSchema.add_extension_schema()` entries are written with an empty `pdfaSchema:property` Seq, which PDF/A requires, so strict parsing (and xmpbox) accepts pypdfbox's own output.
- Fonts: `CFFParser.parse` reads the CFF header and the Name, Top DICT, String and Global Subr INDEXes the way upstream does before handing the font to fontTools, so an illegal header or INDEX offSize, or a broken Name INDEX, raises `OSError` as in PDFBox instead of parsing on.
- Rendering: `PDFRenderer.process_operator` applies PDFBox's `operatorException` triage instead of swallowing every error. Missing operand, resource and image-reader errors are logged at error; an empty graphics stack, any `Do` failure and a corrupt inflate are logged at warning; other `OSError`s (e.g. an overflowing `cm`) abort the render; `ValueError` / `TypeError` / `IndexError` are no longer swallowed.
- Rendering: an unbalanced `Q` raises `EmptyGraphicsStackException` and an unresolved XObject name raises `MissingResourceException` inside the renderer (both still logged and skipped, as in PDFBox).
- Names: `COSName.get_name()` falls back to ISO-8859-1 when the bytes are not valid UTF-8, as PDFBox 3.0.8 does (PDFBOX-6178). It was Windows-1252, so 0x80-0x9F now decode to U+0080-U+009F.
- Splitting and importing: resource references whose keys `import_page` resets no longer share one resource-cache entry. Split parts, and the source document after a split, had all fonts resolving to the first font, which garbled extracted text.
- Writing: a compressed save numbers objects breadth first from /Root then /Info, as upstream's compression pool does, so a new document's catalog is object 1. The object-stream and xref-stream dictionaries use upstream's key order.
- Writing: an indirect `/Length` that still matches the stream body stays a reference, so its length object is kept on later saves. It used to be written direct, which orphaned the length object, and a second compressed save dropped it.
- pdmodel: color and image byte quantization matches Java. `PDColor.to_rgb_int` and the sampled-image decode round half up in float32 (a NaN decode gives 0 instead of raising). Lab, CalGray and CalRGB `to_rgb_image`, the Indexed color table and DeviceN/Separation image conversion truncate. DeviceRGB and DeviceGray images copy samples unchanged. The SMask `/Matte` un-premultiply uses PDFBox's Q16.15 fixed-point math.
- pdmodel: `PDPageTree.get` uses the flat `/Kids` shortcut only when every kid is a leaf page, so a `/Count` equal to the `/Kids` length no longer maps an index onto the wrong page when a kid is a `/Pages` node or not a dictionary.
- pdmodel: `PDAppearanceEntry.get_sub_dictionary` iterates appearance states in PDFBox's `HashMap` order, so `PDCheckBox.get_on_value` and `PDButton.get_on_values` pick the same first on-state as PDFBox 3.0.8 when a widget has several non-Off states.
- Tests: debugger UI tests that open Tk windows are marked `tk` automatically and deselected by default; run them with `pytest -m tk`.
- Tests: removed 968 coverage-wave test files that added no line or branch coverage (same 97.91% combined coverage, verified by a run of the kept set).
- Signing: `PDVisibleSignDesigner` built from a file path or a random-access source reads the page size from the PDF and closes it, as upstream; it used to import a loader function that does not exist and silently left the size at 0. Load errors now propagate.
- Signing: `SignatureOptions.set_visual_signature` / `init_from_random_access_read` parse the visual-signature PDF; they used to hand the parser a raw stream and call a method `COSDocument` does not have.
- Text: `LegacyPDFStreamEngine.compute_font_height` maps a Type 3 glyph height through the font matrix as upstream; it raised `AttributeError` on the list-shaped matrix.
- Tools: `ExtractImages` resolves an ExtGState `/SMask` through the typed soft mask and processes its group; it raised `AttributeError` on any page with a soft-mask ExtGState.
- Typing: the package passes `mypy --strict` (2,436 errors fixed with annotations; no behavior change). `mypy` is now part of the local pre-push gate.
- Dependencies: lock file moves to cryptography 51.0.1 (floor unchanged).

### 2.6.2 (2026-11-23)

- Performance: cross-reference streams decode in bulk (load of a 127k-object file -25%), and saving writes object keys, names, integers and strings with fewer calls (save -4%, uncompressed save about -20% in the writer). Decrypting strings on load derives each object's key once and reuses the AES context (AES-256 decrypt pass -45%). Output is byte-identical.
- Performance: the object pool is keyed by object number internally, so parsing a reference no longer builds a throwaway `COSObjectKey`, and the pool is filled in bulk at load (load -6 to -10%, save -3 to -4%, split -3 to -5%). The public pool API is unchanged.
- Performance: the object parser reads more value types per regex match, builds containers and links them to the document in one step, and skips the decryption walk for objects without strings (per-object parse -19 to -26%; save -10 to -12%, merge -8%, split -10%). Object graphs and output are identical.

### 2.6.1 (2026-11-22)

- **Fix:** saving a document over the file it was loaded from (`doc.save(same_path)`, also `save_incremental`) no longer wipes the file. Files larger than the read buffer used to come out a few hundred bytes long, or the save raised `OSError` midway. pypdfbox now writes to a temp file in the same folder and swaps it in after a successful save, keeping permissions and symlinks; a failed save leaves the original untouched.
- **Performance:** save about 15% faster on large files (the 756-page PDF spec: 4.33 s to 3.69 s), merge and split about 6% faster, with byte-identical output. In a file larger than the read buffer, lazily loaded objects are read from a small cache of 64 KiB pages read at an offset, instead of a seek plus a read through the shared cursor per object (objects are visited in number order, not file order); a file that has changed since it was opened drops the cache and reads as before. Names with `#XX` escapes are decoded in the parser's fast path instead of byte by byte.
- **Performance:** text extraction about 7% faster on large documents (the 756-page PDF spec: 5.12 s to 4.75 s; the first 50 pages about 3%), with identical output. `get_text` reads content-stream operands as plain numbers and bytes straight from the tokenizer instead of building a COS object per token, matches a run of numbers with its operator (and a plain `TJ` array or `MCID` dictionary) in one step, and skips the operators text extraction ignores. A stripper subclass that overrides a dispatch or show-text hook keeps the classic token loop.

### 2.6.0 (2026-11-21)

- **Performance:** text extraction about 2.3x faster on large documents (the 756-page PDF spec: 12.3 s to 5.4 s), and save, merge and split 12-15% faster, with byte-identical output. `get_text` lays out each page from compact per-page glyph columns instead of one `TextPosition` object per glyph; pages using a feature this path does not cover, or a stripper subclass that overrides a layout hook, use the classic path. On those columnar pages `get_characters_by_article()` builds its `TextPosition` objects the first time it is read (same values; repeated reads return the same objects), and the internal `_characters_by_article` attribute is now a property. Objects are read in one pass, dictionary parsing and tokenizing are leaner, `PDFCloneUtility` copies dictionaries without rehashing keys, and the writer does less work per object.
- **Text extraction:** `/ActualText` replacement is kept as written (no bidi
  reordering or normalization) and `TextPosition.is_from_actual_text()` marks
  the replacing glyph; the old span flag is now `in_actual_text_span`
  (PDFBOX-6281). Only the outermost `/ActualText` applies, unclosed marked
  content resets at each page, `PDMarkedContent.get_struct_parent()` is set
  from `/StructParents`, and `PDFMarkedContentExtractor` walks forms on `Do`
  (PDFBOX-6311, 6338, 6303). Underscore ligature names such as `f_f_i` map to
  their parts (PDFBOX-6322).
- **Fonts:** charstring subroutine limits (Type 1: 106 levels, Type 2: 150
  calls per glyph) on the ported parsers and every fontTools draw path; an
  over-limit glyph raises `OSError` and renders empty (PDFBOX-6308). cmap
  formats 8, 12, 13 skip unsorted groups and cap the count (PDFBOX-6297);
  CFF matrix fix (PDFBOX-6324); malformed `/W` and `/W2` warn and skip
  (PDFBOX-6319); non-embedded Identity CIDFontType2 uses CID as GID when the
  substitute is the same font (PDFBOX-6288, 5384).
- **Rendering and printing:** cyclic optional content `/VE` expressions are
  detected (PDFBOX-6315); OCG `/Usage` states apply per destination; the
  default destination is `None` (EXPORT for `render_image`, VIEW for
  `render_page_to_graphics`) and printing uses PRINT, as upstream.
- **Filters and functions:** ASCII85 and ASCIIHex skip all PDF whitespace and
  `ASCII85InputStream` uses the filter decoder (PDFBOX-6330, 6317); a
  non-positive predictor row length raises `OSError` instead of hanging
  (PDFBOX-6304); type 4 `not`, `roll`, `eq`/`ne` and error handling follow
  upstream (PDFBOX-6331, 6320); type 0 and type 3 bounds checks (PDFBOX-6332,
  6333).
- **Encryption and XMP:** missing `/U` or `/O` raises `OSError`
  (PDFBOX-6329); key lengths under 40 bits are rejected and V=1 always uses
  40 bits, while `/Length 0` keeps its default with a `DeprecationWarning`
  (PDFBOX-6316); `has_security_handler()` is no longer inverted and loaded
  documents get their `/Filter` handler (PDFBOX-6313); SaslPrep accepts
  astral-plane characters (PDFBOX-6314); a malformed `<?xpacket end ...?>` is
  rejected (PDFBOX-6334).
- **Document model:** structure-tree merges offset `/StructParent(s)` on
  image and form XObjects (PDFBOX-6301); page-tree `/Count` updates reach
  every ancestor and stop on cycles, and removing an orphan page warns
  (`DeprecationWarning`; 3.0 will raise) (PDFBOX-6318); new
  `PDDocument.add_font_for_subsetting` (PDFBOX-6170);
  `PDVisibleSignDesigner.use_user_space_coordinates` (PDFBOX-6307).
- Locked dependencies upgraded (imagecodecs 2026.11.11, numpy 2.5.5).

### 2.5.0 (2026-10-31)

- **Merging:** page labels merge through `PDPageLabels` (`/Kids` trees kept,
  a label-less file gets default numbering); `/Lang` and
  `/ViewerPreferences` are merged for untagged files; destination checks
  and optimized-mode version follow upstream (PDFBOX-6296, 6300, 6299).
- **Splitting:** `split()` checks the page range (setters in any order),
  keeps ids and roles per output file, and closes created documents on
  failure (PDFBOX-6283).
- **Fonts:** non-embedded CIDFontType2 under Identity-H/V writes the
  substitute's glyph ids; substitute space width and Unicode glyph lookup
  for Identity-ordered substitutes (PDFBOX-6292, 6293); per-codepoint width
  cache (PDFBOX-6287).
- **Signing examples:** `SigUtils.open_url` is a hardened real port
  (PDFBOX-6291); invalid example signatures and the DocMDP crash are fixed;
  encrypted files can be signed (PDFBOX-6289).
- **Robustness:** the parser applies upstream's `MAX_RECURSION_DEPTH` (500)
  instead of leaking `RecursionError`; the writer handles deep direct
  nesting iteratively; an unreachable unclosed `COSDocument` is no longer
  closed by its finalizer; `PDFCloneUtility` keeps sources alive so ids are
  not reused.
- **Performance:** image sample decode 15 to 20 times faster, JBIG2 about
  5 times faster, CMap parsing 3.4 times faster, faster loads and
  object-stream saves; output byte-identical.
- fontTools 4.68.0 in the lock file.

### 2.4.0 (2026-10-24)

- **Python 3.15** supported alongside 3.14 (`skia-python>=144.1`).
- **Text extraction** works glyph by glyph with PDFBox's line, word,
  paragraph, duplicate and diacritic logic; output matches PDFBox 3.0.8.
- **`import_page`** makes a shallow copy like upstream; `Splitter` output
  matches PDFBox object for object.
- **Loading** an encrypted PDF without a password tries the empty password
  (`DeprecationWarning` when that fails; 3.0 will raise like PDFBox);
  owner-password-only files decrypt on load; RC4 keys of 48 to 120 bits
  work; damaged xref tables are repaired like upstream `checkXrefOffsets`.
- **Fixes:** `PDType1Font(Standard14Fonts.FontName...)`, UCS2 decoding for
  composite fonts without `/ToUnicode`, Helvetica fallback for missing
  fonts, blend modes over transparent backdrops, SASLprep on 3.15, lazy
  TrueType collection scanning.
- **Performance:** large files several times faster (for example text
  extraction of the ISO 32000 spec 29.4 s to 9.8 s).

### 2.3.1 (2026-10-19)

- Pages of a loaded document share the document's resource cache, as
  upstream does.
- Only final `vMAJOR.MINOR.PATCH` tags publish to PyPI.

### 2.3.0 (2026-10-19)

- **`show_text` encodes through the font** (fixes embedded Type 0 and
  TrueType text), fonts are subset on save, and GSUB substitutions work.
- **Rendering:** embedded Type 0 fonts about 65 times faster; opt-in
  TrueType hinting (PDFBOX-3293).
- **3.0.9 forward-ports:** PDFBOX-6283 (named destinations in split
  output), 6286, 6200, 6287.
- Locked Pillow 13.0.0, fontTools 4.67.0, numpy 2.5.4.

### 2.2.0 (2026-10-10)

- **3.0.9 forward-ports:** parsing and saving (PDFBOX-6167, 6270, 6271),
  merging and document model (6274, 6275, 6276, 6277, 6221), color (5074,
  5079, 6260 adapted to D65, 6258, 6264), fonts (5953, 6251, 5960, 6249
  unified CJK substitution), rendering (5250, 6077).
- Non-embedded `PDCIDFontType2` / `PDCIDFontType0` use font-mapper
  substitutes, as upstream always has.

### 2.1.0 (2026-10-09)

- Every shipped file is permissively licensed: bundled substitute fonts
  moved from Liberation (OFL) to Arimo, Tinos and Cousine (Apache-2.0);
  `License-Expression` covers APAFML and Bitstream-Vera / Arev.
- `OcspHelper` is a complete port (responder signature, lookup, nonce,
  freshness and chain checks; key-hash lookup fixed).

### 2.0.0 (2026-09-20)

- **Breaking:** Python 3.14 is the floor; first PDFBox 4.0 API removals
  (`PDIndexed` no-arg constructor and setters,
  `PDVisibleSigBuilder.append_raw_commands`); the PDFBOX-6175
  CIDFont/FontDescriptor caching that upstream reverted is backed out.
- **Behavior:** `Overlay` centring (PDFBOX-6048), `usecmap` parent lookup,
  Type 1 `rmoveto` operands, positional `/Headers` arrays,
  `show_text_with_positioning` checks.
- **Security floors:** `cryptography>=50`, `Pillow>=12.3.0`.
- Pluggable glyph layout (PDFBOX-4951); 3.0.8 and 3.0.9 forward-ports
  (PDFBOX-6145, 6227 to 6229, 6231, 6236, 6242, 6243, 6251, 6255, 6257,
  6261, 6265 to 6267); subsampled JBIG2 rasters keep their last row and
  column; the oracle runs against PDFBox 3.0.8.

### 1.0.0 (2026-07-20)

- First stable release: full method-surface parity with PDFBox 3.0.x,
  oracle-verified; 3.0.8 forward-ports (PDFBOX-6150, 6173, 6176, 6185,
  6189, 6203, 6206, 6207, 6210, 6216); rendering about 5.4 times faster.

## See also

- [`PROVENANCE.md`](PROVENANCE.md): per-file upstream porting provenance (Apache 2.0 §4(b)).
- [GitHub Releases](https://github.com/mehdyhaghy/pypdfbox/releases): full notes for each release.
