from __future__ import annotations

from dataclasses import dataclass

from . import (color, cropwork, evidence, focus, framing, matte, motion, outputcheck,
               printproof, registration, retakes, silhouette, slateproof, takes)
from .model import StudioError, document


@dataclass(frozen=True)
class Entry:
    key: str
    group: str
    title: str
    action: object
    fields: tuple[str, ...]
    details: str
    crop_basis: str = "stage"
    derived: str | None = None
    hidden: bool = False

    def display(self):
        return dict(key=self.key,group=self.group,title=self.title,fields=list(self.fields),
                    details=self.details,crop_basis=self.crop_basis,derived=self.derived,
                    hidden=self.hidden)


def declare(key, group, title, action, fields, details, crop="stage", derived=None, hidden=False):
    return Entry(key,group,title,action,tuple(fields.split()),details,crop,derived,hidden)


CATALOG = [
    declare("slate-join","Take desk","Take join preview",takes.stage_join_preview,
            "first_take a second_take b area threshold change_floor",
            "Compare two original slate frames in the same source-pixel area."),
    declare("slate-contact","Take desk","Slate contact log",takes.take_contact,"take first last",
            "Read capture frame numbers, proofs, repeated bytes and missing ranges."),
    declare("slate-point","Take desk","Original frame witness",takes.take_point,"take original_frame area",
            "Open one original and read its local exposure and slate mark.","slate"),
    declare("slate-cadence","Take desk","Capture cadence",takes.camera_cadence,"take",
            "Read gaps and time-order changes from the original slate."),
    declare("slate-links","Take desk","Placed source links",takes.slate_stage_links,"take",
            "Which stage keys are direct uses of the captured source?"),
    declare("archive-crop","Take desk","Capture crop exposure",slateproof.archive_crop,
            "take original_frame area clip_level","Read exposure on the actual source image at this slate number.","slate"),
    declare("slate-gallery","Take desk","Capture witness gallery",slateproof.slate_contact_crop,
            "take first last area columns tile","Lay out an identical pixel window across a captured slate.","slate"),
    declare("slate-witness","Take desk","Capture witness readout",slateproof.slate_summary,
            "take first last area minimum_size evidence","Read actual available area and camera times within a source span.","slate"),
    declare("retake-board","Take desk","Retake board",retakes.retake_board,"span area layer show minimum_area include_props",
            "Prepare the crew's current action list from staged evidence and notes."),
    declare("availability","Take desk","Layer availability",retakes.stage_availability,"span layer",
            "Separate direct keys, holds, interpolated positions and references."),
    declare("markers","Take desk","Stage key notes",retakes.frame_markers,"span layer",
            "Locate the actual keys carrying reference and crew notes."),
    declare("point","Stage evidence","Visible source at point",evidence.measure_pick,"frame point",
            "Read actual source coordinates and visible contribution after foreground covering."),
    declare("ownership","Stage evidence","Visible layer areas",evidence.area_ownership,"frame area threshold",
            "Compare each raw footprint with what appears in the image."),
    declare("overlap","Stage evidence","Front and back overlap",evidence.required_overlap,
            "frame area front back threshold minimum_size",
            "Measure connected occlusion regions and visible back-layer area."),
    declare("holes","Stage evidence","Composite evidence gaps",evidence.evidence_gaps,
            "frame area threshold minimum_size","Locate missing opacity and show which gaps touch the crop."),
    declare("frame-change","Stage evidence","Compare staged frames",evidence.compare_frames,
            "frame other area threshold mode split","Read lost support and shared color changes separately."),
    declare("backdrop-safety","Stage evidence","Backdrop coverage",evidence.background_safety,
            "span area layer threshold","Locate background evidence missing in part or all of a span."),
    declare("safe-margin","Stage evidence","Visible safe margin",evidence.selective_margin,
            "frame area layer threshold margin","Measure clearance of visible paper from the witness frame."),
    declare("overlap-frames","Stage evidence","Occlusion timing",silhouette.overlap_trace,
            "span area layer other_layer threshold minimum_size","Read when two layer silhouettes overlap."),
    declare("pivot","Motion","Puppet pivot path",motion.pivot_path,"span frame area layer pivot",
            "Trace a source pivot through the stage, with evidence breaks and distance."),
    declare("rotation","Motion","Position and rotation steps",motion.rotation_steps,
            "span layer angle_limit position_limit","Find jumps between consecutive placed images."),
    declare("holds","Motion","Exposure holds",motion.exposure_runs,"span layer",
            "See consecutive frames that share a pasted exposure and position."),
    declare("containment","Motion","Visible containment",motion.track_containment,
            "span area layer threshold margin","Find what is actually visible outside or close to a crop."),
    declare("anchors","Motion","Two puppet anchors",motion.paired_anchors,"span frame area layer first_anchor second_anchor",
            "Follow the separation and direction of two solid source locations."),
    declare("pair-match","Registration","Manual camera fit",registration.pair_registration,
            "frame other area layer pairs mode threshold tolerance trim","Fit camera shift, rigid or scaled alignment to paired marks."),
    declare("camera-nudge","Registration","Texture camera match",registration.camera_nudge,
            "frame other area layer max_x max_y minimum_common threshold",
            "Rank aligned crops using normalized correlation on shared photographed pixels."),
    declare("border-witness","Registration","Registered border support",registration.border_witness,
            "frame other area layer dx dy threshold","Read the actual shared and single-image evidence after shifting."),
    declare("alpha-islands","Cutout","Matte islands",silhouette.alpha_islands,
            "asset area threshold minimum_size connectivity","Read separate paper pieces in the source alpha.","asset"),
    declare("feather","Cutout","Matte band width",silhouette.feather_width,
            "asset area low high","Measure the alpha band relative to the solid paper core.","asset"),
    declare("counter","Cutout","Enclosed matte openings",silhouette.counter_openings,
            "asset area threshold minimum_size","See openings and their actual source dimensions.","asset"),
    declare("crossing","Cutout","Alpha line profile",silhouette.line_crossings,
            "asset area start end threshold","Read the successive solid portions along a source line.","asset"),
    declare("grain","Cutout","Paper grain ridges",silhouette.grain_coherence,"asset area radius axis",
            "Estimate texture ridges in sufficiently opaque paper.","asset"),
    declare("choke","Cutout","Choke or soften edge",matte.matte_grow,
            "asset area radius operation threshold","Preview an edge treatment and save a separate working copy.","asset","matte"),
    declare("chroma","Cutout","Remove backdrop color",matte.key_preview,
            "asset area background sample sample_radius tolerance feather brightness_weight",
            "Sample the painted backdrop and remove it without changing the original.","asset","key"),
    declare("specks","Cutout","Clean disconnected specks",matte.remove_specks,
            "asset area threshold maximum_island protect_edge",
            "Preview which isolated paper crumbs would be removed from a working copy.","asset","specks"),
    declare("spill","Cutout","Backdrop spill",matte.fringe_spill,
            "asset area background sample sample_radius low high tolerance",
            "Measure the direction of the old backdrop color at mixed pixels.","asset"),
    declare("cutout-quality","Cutout","Cutout margin check",matte.cutout_quality,"asset area threshold",
            "See which alpha support touches the source edge.","asset"),
    declare("hist","Lighting","Linear exposure histogram",color.histogram,
            "asset frame area threshold bins","Read the usable exposure of a stage frame or a source image.","optional_asset"),
    declare("neutral","Lighting","Neutral reference spots",color.neutral_readings,
            "asset frame area spots radius tolerance","Measure the supported neutral tone and suggested channel gains.","optional_asset"),
    declare("color-copy","Lighting","Source exposure adjustment",color.exposure_preview,
            "asset area red green blue stops lift other_asset start end backup_stops clip_level threshold radius",
            "Preview linear color gains and clipping, or repair a clipped crease from a backup.","asset","color"),
    declare("drift","Lighting","Exposure drift through frames",color.exposure_drift,
            "span reference area threshold","Compare the light level on common support to a reference stage frame."),
    declare("saturation","Lighting","Color saturation map",color.saturation_map,
            "asset frame area high low","Locate very saturated pixels on photographed support.","optional_asset"),
    declare("light-match","Lighting","Pair lighting patches",color.light_patch_match,
            "asset other_asset area other_area display patches baseline tolerance minimum strategy clip_level step",
            "Read RGB exposure ratios between two equally sized patches, or fit one tier per original across a patch table.","asset"),
    declare("ruler","Framing","Physical ruler",framing.ruler_check,
            "frame area start end measure_start measure_end millimeters threshold",
            "Compare the measured length and the portions with actual stage evidence."),
    declare("aspect","Framing","Aspect-ratio witnesses",framing.aspect_witness,
            "frame area aspect threshold","Show what evidence survives three crops at the same output aspect."),
    declare("horizon","Framing","Guide and horizon trace",framing.horizon_sample,
            "frame area start end radius bins threshold","Follow high-contrast detail beside an approximate guide."),
    declare("safe-areas","Framing","Safe-area evidence through a span",framing.safe_areas,
            "span area margin_ratio threshold","Compare the shared support inside and outside text-safe margins."),
    declare("hold-center","Framing","Visible performer center",framing.hold_centering,
            "span area layer threshold","Trace the actual visible performer centroid rather than the crop rectangle."),
    declare("focus-detail","Focus","Detail energy patches",focus.detail_energy,
            "asset frame area radius tile minimum_common threshold",
            "Measure fine transitions inside actual opacity support.","optional_asset"),
    declare("focus-rank","Focus","Compare focus on common support",focus.by_focus,
            "span area threshold radius minimum_size","Rank the captured focus level on a common image patch."),
    declare("focus-line","Focus","Cross-edge sharpness profile",focus.edge_focus,
            "asset frame area start end threshold","Draw a test line and inspect the source-supported edge transition.","optional_asset"),
    declare("highlights","Focus","Channel clipping hotspots",focus.clipping_hotspots,
            "asset frame area threshold clip_level minimum_size","Find connected near-clipping regions and their channels.","optional_asset"),
    declare("grain-noise","Focus","Flat-patch grain estimate",focus.grain_noise,
            "asset frame area tile minimum_size detail_limit",
            "Estimate small noise on flat patches and flag those dominated by texture.","optional_asset"),
    declare("appearance","Output proof","Backing color comparison",outputcheck.appearance_comparison,
            "frame area dark light threshold keep","See translucent paper against two different presentation backings."),
    declare("resample","Output proof","Resampling comparison",outputcheck.print_resample,
            "frame area limit threshold","Compare three output scales and which solid areas would change."),
    declare("stability","Output proof","Common-frame image stability",outputcheck.film_stability,
            "span area mode threshold deviation","Mark variation over at least three aligned stage frames."),
    declare("profile","Output proof","Strip evidence profile",outputcheck.visible_profile,
            "frame area axis bins threshold","Read supported color and opacity at successive positions."),
    declare("border-safe","Output proof","Edge safety check",outputcheck.edge_safety,
            "frame area threshold radius","Distinguish transparent and part-transparent pixels at the output border."),
    declare("reshape","Cutout","Crop and reorient a source",cropwork.reshape_cutout,
            "asset area turns mirror padding target_width kernel","Save an independently cropped and oriented paper source.","asset","reshape"),
    declare("disk-mask","Cutout","Circular holdout masks",cropwork.mask_circles,
            "asset area circles coverage smooth","Clear or keep selected disk areas in a working copy.","asset","disk-mask"),
    declare("material","Cutout","Material color cards",cropwork.material_cards,
            "asset area tile threshold minimum_common","Sample supported median colors across a cutout.","asset"),
    declare("stencils","Cutout","Compare translated matte stencils",cropwork.stencil_difference,
            "asset other_asset area dx dy threshold radius","Distinguish shared alpha and shifted stencil edges.","asset"),
    declare("palette-contact","Cutout","Compare material backings",cropwork.palette_contact,
            "asset other_asset target_width threshold","Sample source RGB on two different sheet backings.","asset"),
    declare("print-layout","Output proof","Actual-size print proof",printproof.print_preview,
            "asset frame area dpi width_mm height_mm paper margin_mm gap_mm copies backing landscape trim",
            "Preview exact-size copies and trim on a physical page.","optional_asset"),
    declare("halftone","Output proof","Halftone substrate preview",printproof.halftone,
            "asset frame area ink paper_tone contrast pitch angle","See positive and negative tone coverage on paper.","optional_asset"),
    declare("print-tones","Output proof","Tone strip evidence",printproof.strip_tones,
            "asset frame area bins threshold","Read the supported tones and their adjacent steps.","optional_asset"),
    # Hidden endpoint aliases for the patch-table and crease-repair vocabulary.
    declare("lighting-table","Lighting","Pair lighting patch table",color.lighting_table,
            "asset other_asset patches baseline tolerance minimum strategy clip_level step",
            "Fit one exposure tier per original from a table of corresponding patches.","asset",hidden=True),
    declare("lighting-plan","Lighting","Pair lighting plan",color.lighting_table,
            "asset other_asset patches baseline tolerance minimum strategy clip_level step",
            "Compare maximum-reference and minimum-brightening exposure tiers.","asset",hidden=True),
    declare("patch-table","Lighting","Lighting patch table",color.lighting_table,
            "patches baseline tolerance minimum strategy",
            "Pair reference patches with an allowed brightness error.","asset",hidden=True),
    declare("pair-lighting","Lighting","Pair lighting patches table",color.lighting_table,
            "patches baseline tolerance minimum strategy",
            "Fit one exposure tier per original from paired reference patches.","asset",hidden=True),
    declare("pair-lighting-patches","Lighting","Pair lighting patch table",color.lighting_table,
            "patches baseline tolerance minimum strategy",
            "Fit one exposure tier per original from paired reference patches.","asset",hidden=True),
    declare("lighting-patches","Lighting","Lighting patches",color.lighting_table,
            "patches baseline tolerance minimum strategy",
            "Fit one exposure tier per original from paired reference patches.","asset",hidden=True),
    declare("light-patches","Lighting","Lighting patches",color.lighting_table,
            "patches baseline tolerance minimum strategy",
            "Fit one exposure tier per original from paired reference patches.","asset",hidden=True),
    declare("patch-match","Lighting","Patch lighting match",color.lighting_table,
            "patches baseline tolerance minimum strategy",
            "Fit one exposure tier per original from paired reference patches.","asset",hidden=True),
    declare("crease-repair","Lighting","Clipped crease backup repair",color.exposure_preview,
            "asset area red green blue stops lift other_asset start end backup_stops clip_level threshold radius",
            "Fill a clipped-white crease from a backup only with matching lighting direction.","asset","color",True),
    declare("crease-fill","Lighting","Crease backup fill",color.exposure_preview,
            "asset stops other_asset start end backup_stops clip_level threshold radius",
            "Fill a clipped-white crease from a aligned backup.","asset","color",True),
]


INDEX = {row.key:row for row in CATALOG}
if len(INDEX) != len(CATALOG):
    raise RuntimeError("Tool keys must be unique")


def descriptors():
    return [row.display() for row in CATALOG]


def run_tool(context, key, raw):
    spec = INDEX.get(key)
    if spec is None:
        raise StudioError("That workbench tool is unavailable")
    raw = document(raw, "tool input")
    result = spec.action(context,raw)
    if not isinstance(result.get("summary"),dict) or not isinstance(result.get("rows"),list):
        raise RuntimeError("An inspector result must carry a summary and rows")
    return result


def asset_transform(context, key, raw):
    if key == "matte":
        return matte.matte_grow(context,raw,export=True)
    if key == "key":
        return matte.key_preview(context,raw,export=True)
    if key == "specks":
        return matte.remove_specks(context,raw,export=True)
    if key in ("color", "crease", "exposure", "lighting"):
        return color.color_copy(context,raw)
    if key == "reshape":
        return cropwork.reshape_cutout(context,raw,export=True)
    if key == "disk-mask":
        return cropwork.mask_circles(context,raw,export=True)
    raise StudioError("Choose a working copy tool")
