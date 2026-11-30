# Workflows

## Typical daily workflow

1. Preview and repair missing GPS coordinates using trusted photos captured
   around the same time.
2. Run a first pass on untagged photos. Review nearby Street Art Cities markers
   and use their evidence to identify and tag known artwork.
3. Review every cluster with **Ctrl+Left/Right** for previous/next and **Tab**
   to move between tag fields. Search by tag substring and use autocomplete
   from the combined public and local artist catalogues to apply recurring
   artist tags quickly.
4. Run a second pass on the now-tagged photos to check whether the same artist
   or artwork already exists on Street Art Cities. Correct obvious GPS drift by
   comparing positions with context photos or Street View, then copy the images
   selected for publication to the temporary folder.

## Generate and review clusters

1. Add and enable one or more photo sources.
2. Set the capture period and ordinary include/exclude tag filters. **Last 24h**
   fills both date and time boundaries using the local clock.
3. Configure Street Art Cities and visual matching, or leave both disabled for
   an offline run.
4. Select **Preview selection**.
5. Optionally preview and apply missing-GPS repairs.
6. Add an optional run label and select **Refresh & run**.
7. Open the completed run from Recent runs.

Changing any source or filter invalidates the preview, GPS plan, and report
action. Disabled actions are grey.

Generate displays the persisted stage, percentage, item count, warnings, and a
bounded live log tail. Progress survives a page refresh because each run writes
`progress.json`. After a page refresh, the generator restores and resumes
polling the newest queued or running run. On completion, the new report is
inserted into **Recent runs** without requiring a page reload.

The adjacent **Cancel** button is enabled only while the current Generate run
is queued or running. Cancellation terminates that run and preserves its
cancelled status in **Recent runs**.

Editing the optional run label after selection preview does not invalidate the
preview or disable **Refresh & run**.

The report opens on the cluster dashboard. Selecting a cluster opens a
resizable two-pane workspace: local photos and tag controls are on the left;
GPS positioning and optional Street Art Cities evidence are on the right.
Dashboard headings sort by index, tag, capture time, photo count, or SAC
status. Previous/Next and **Ctrl+Left/Right** follow that dashboard order.

## Compare with Street Art Cities

Enable **Compare with Street Art Cities**, choose or enter a lowercase city
slug, and run the report. The run refreshes the city's complete public marker
set, then considers only markers within `matching.candidate_radius_m` of each
cluster. Same-artist candidates rank before other nearby markers.

Enable visual matching to download and locally compare a bounded number of
candidate reference images. A failed or invalid image is shown on that
candidate and does not discard the rest of the report. See
[Street Art Cities integration](sac-integration.md).

## Repair missing GPS

Target roles identify sources whose missing coordinates may be changed.
Reference roles identify trusted GPS-bearing photos. A source can have both
roles. Preview lists every target, reference, status, and capture-time
difference. Apply replays only that persisted fingerprinted plan and logs every
completed write.

## Edit a cluster

The detail page reloads current tags and coordinates from disk. Drag the
vertical divider to resize the two columns and a horizontal photo divider to
resize previews. Every image shows its filename, current tags, proposals,
artist-assisted free-form input, Explorer/default-app actions, and a full-size
link.

Primary photos are selected by default; context photos are not. Tags can be
applied directly to one image, the selected images, or every cluster image.
`_unknown` and `_Wall_` remain available as workflow proposals. A proposal is
only offered where it would actually change something: an image lists only the
tags it does not already carry, and the cluster-wide proposal row hides any tag
that is already on every image. Autocomplete still offers every known tag.

The GPS map shows primary, context, and Street Art Cities positions; drag its
target and preview the move for the selected images. GPS actions show exact
files and before/after values before a separate apply confirmation.

Tags found on every cluster image appear once in **On all photos**, where they
can be removed directly from the complete cluster. Autocomplete ignores
accents and separators while matching, but ranks literal accent-preserving
matches first. For example, `more` finds `Morèje`, `nô` prioritizes `Nô`, and
`l'emp` or `lemp` finds `L_Empreinte_Jo_V`. Typing `_W` places `_Wall_` first,
while `_U` prioritizes `_unknown`. Tab and Shift+Tab move directly between
cluster/per-image tag editors, and the first tag editor receives focus whenever
a cluster page opens. After Enter applies a tag and reloads the current cluster,
focus returns to the same cluster or photo-specific editor for repeated entry.

The × button removes an existing tag immediately. **Add**, **Add to all**, and
**Add to selected** also write immediately; pressing Enter in a tag editor is
equivalent to its default Add action. Internal exact plans still provide
fingerprint validation, atomic writes, and change logs. The cluster reloads so
new labels are immediately visible. Artist tags mapped by the combined
catalogue include direct Street Art Cities and Instagram links beside both
common and photo-specific tags.
When a newly added non-internal tag is absent from both artist catalogues, a
helper asks the user to confirm its Street Art Cities slug and Instagram
handle. Existing candidate name/slug suggestions remain prefilled. When the
popup has a slug (or it is changed), it reads that artist's public SAC profile
to fill the empty Instagram field from the artist's own social links. Typed
values are preserved and stale replies are ignored. Lookup failures are shown
without blocking manual entry; only Save writes the CSV.
Its destination selector defaults to the committed `artists.csv`, with
the gitignored `artists.local.csv` available for user-only additions. A missing
selected file is created automatically. Tags beginning with `_` never trigger
this helper.

To fix one image independently, click its blue/grey map point to select it,
view its thumbnail, and drag it. The map shows the number of pending markers
and an **Apply** action. Moving the red target enables a green **Apply to all**
action. Both actions build the exact plan internally, show the file/coordinate
confirmation, and only then write. Multiple independently moved points retain
distinct destination coordinates.

The bundled Leaflet map starts with an offline coordinate grid when Street Art
Cities matching is disabled. OpenStreetMap, Esri satellite, OpenTopoMap, and
CARTO base maps can be selected as network display context; their tiles are
never used as proposal or matching evidence.
The current red target also provides direct **Google Maps** and **Street View**
links that update whenever the target moves.

Street Art Cities candidate status is green for active markers and red for
removed markers. Each candidate links to its marker, its SAC artist page when
an artist slug exists, and the artist's Instagram profile when that handle is
available in the combined artist catalogues.
Visual similarity is shown as a percentage: red below 25%, orange below 50%,
light green below 75%, and strong green from 75% upward.
The cluster dashboard uses green for `likely-present`/`present`, amber for
`review`, blue for `likely-new`, and grey for offline reports.

## Propose a new Street Art Cities artwork

Select **Push to SAC** on a cluster or one of its photos. A new local browser
tab shows the complete proposal before any network write: ordered images,
attribution, coordinates, city, title, description, artists, core tags,
advanced attributes, and the reviewer comment are all editable.

The form preselects only the photo used to open it. It prefills one artist row
per artist tag on that photo (plus the cluster tag): tags mapped in the
combined public and local artist catalogues use their SAC artist ID, and
unmapped tags are offered as new artist names. The primary artist—the mapped
cluster tag, else the first mapped tag—comes first; rows can be removed,
added, or edited and are submitted in order. Instagram and the optional
description come from the primary artist; advanced defaults from
`paths.artist_descriptions` are merged across all prefilled artists, with
list values combined and single values kept from the primary artist.
Confirming the form
revalidates every selected file fingerprint, requests SAC upload links, uploads
the original bytes, and submits one marker-creation edit. Third-party edits
remain submitted for manual review, and the result links to SAC's review queue.
An interrupted submission retains its durable `_plans/sac-create-*.json`
receipt so already uploaded images are not uploaded again on an unchanged
retry. If SAC rejects an expired authorization during submission, reconnect
the API and confirm the unchanged form again; the rejected token is discarded
and completed image uploads are reused. OAuth tokens are never written to the receipt.

Cluster review matches its photo paths against durable SAC creation receipts.
A submitted edit shows a **Pending SAC approval** warning and suppresses the
duplicate **Push to SAC** action. **Refresh SAC status** uses
`GET /api/edits/mine`, which returns the connected user's own edits even when
they cannot approve them, and updates the receipt to accepted or rejected.
The run dashboard also marks matching clusters with a **pending approval**
badge and links directly to the submitted edit.

## Runs

Each run owns a directory containing its config snapshot, manifest, command,
log, progress, preview, JSON report, and Markdown report. Active runs can be
cancelled. Inactive runs can be deleted from the generator after confirmation.

When the OAuth Markers API is selected, connect Street Art Cities before
generating the report. A disconnected start is rejected before a run is
created; the generator hides its inactive progress panel and displays the
reconnect requirement with a **Connect API** action instead of remaining at
queued 0%. Successful authorization returns directly to the generator and
restores the unchanged selection preview for the current browser tab, so the
report can start without scanning the selection again.
