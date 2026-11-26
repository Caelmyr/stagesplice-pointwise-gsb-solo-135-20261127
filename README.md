# StageSplice

StageSplice is a local workbench for photographed cutouts and layered stop-motion shots.
A shot can retain the source captures, a staged frame timeline and the crew's retake notes.
The built-in **The Lantern Bird** sample consists of procedurally generated paper images.
Its shots and capture times are demonstration data.

## Start the studio

With Docker and the Docker Compose plugin installed, open a terminal in this directory and run:

```sh
docker compose up --build
```

Open [the local studio](http://127.0.0.1:19940). Stop with Ctrl+C.
The `studio-library` volume retains the SQLite library and normalized image files.
Set `STAGESPLICE_PORT` to use a different host port.

For a Python 3.11 environment, install the dependencies in `requirements.txt` and run `./start.sh`.
Set the environment variable `STAGESPLICE_DATA` to choose the data directory.
The default outside Docker is the ignored `.local` directory.

## Work with a shot

1. Open the sample or create a new shot. Import PNG, JPEG, WebP or a single-page TIFF.
2. Add a backdrop, performer or prop layer. Choose a frame and a source image, then set the placement.
   An explicit image-free key clears a layer. Between keys you can hold or interpolate the same source.
3. In **Capture slates**, give original captures their camera frame numbers and mark the ones checked on set.
   **Take join preview** compares two originals over the same witness region.
4. In **Inspect**, choose a reading. Stage and source pixel coordinates keep their own units.
   Drag a witness rectangle on the matching preview or fill coordinates directly.
5. Use **Retake notes** and **Retake board** to arrange a fresh check on set.
6. Export a single PNG, a PNG sequence, a motion preview, a contact sheet, crew timing or an original-source bundle.
   The source bundle can reopen as a new shot. Tick the option to include unplaced source images if you want their capture slates in the copy.

## Measurements

- **Stage evidence** shows alpha, source coordinates, actual foreground contribution, opaque gaps and overlaps.
- **Motion** compares pivots, placement jumps, held exposures, performer bounds and anchor distances.
- **Cutout** measures alpha islands, edge width and line crossings, maps texture and keeps edits as independent working copies.
- **Registration** supports a manual pair fit and a bounded single-frame translation search. The border reading distinguishes shared and single-source evidence.
- **Lighting and focus** use sufficient opacity to read tone, contrast, color, shadow clipping and texture.
  These are support-based comparisons under the same shot setup.

### Pair lighting patches and crease repair

In **Inspect → Lighting → Pair lighting patches**, fill one row per reference paper color seen by two
originals: the two sources, equal-sized source areas and the allowed brightness error (EV). Transparent
and clipped-white pixels are excluded from every measurement. Choose one original as the baseline and
compare the two generated tables:

- **Most reference paper colors** — the closest fit that keeps every usable filled patch inside its error.
- **Smallest maximum brightening** — the dimmest legal tiers inside the same error bands.

Both report how many references they keep. A source with no chain of used real patches reaching the
baseline is returned blank (`null`) rather than guessed. **Choose this set** carries each source's tier
into **Source exposure adjustment**.

There, pick a backup source and draw a line along a clipped-white crease (start/end coordinates also
work). The unclipped ends establish which crease side is brighter. The middle is copied from the backup
only at pixels the backup actually captured (opaque and not clipped white) and only when its side
direction agrees after the selected tier is applied. Reversed direction, transparency or a clipped
backup leaves the actual gap, and current unclipped paper texture is never overwritten. **Save working
copy** writes a separate derived source; ordinary pair comparison and single-source adjustments are
unchanged. The same operations are available through `POST /api/shots/<id>/inspect/light-match` and
`POST /api/shots/<id>/working-copy/color`.

- **Framing** checks aspect ratios, guides, effective ruler length and visible title-safe areas.
- **Output proof** compares resampling and backing colors, previews a halftone and exports an actual-size print proof.

## Image storage and limits

The original uploaded bytes are kept separately. The working image follows EXIF orientation and is converted to sRGB when a usable ICC profile is present. The compositor applies placements in back-to-front order using linear-light premultiplied interpolation, with alpha preserved in a PNG export. Original captures and derived files have separate identities.

A source file is limited to 18 MiB, 12,582,912 pixels and 8,192 pixels per side. A shot supports up to 240 frames, 12 layers, 144 sources and 300 MiB of uploaded images. Sample-based readouts can ask for a shorter interval or a smaller region to stay within the local memory budget. The motion GIF is a bounded preview. Frame timing and source mapping remain explicit in the PNG sequence index.

The studio binds to loopback on the host and is designed for one local workspace. The SQLite revision check blocks conflicting scene saves. The File Library, capture slates and current shots can be opened again after restart.
