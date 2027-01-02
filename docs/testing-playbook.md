# QGIS plugin test playbook

Hands-on checks for the parts of the plugin that automated tests cannot
reach: the interactive flows. Work top to bottom, they build on each
other. Roughly 45 minutes for all of it, and any single test stands
alone if you only have ten minutes.

Everything here targets the public demo at https://demo.gratisgis.org.

---

## Before you start

1. **Check the version.** `Plugins > Manage and Install Plugins >
   Installed`, find GratisGIS. It should read **1.1.0**.
2. **Check you are signed in.** `Plugins > GratisGIS > Manage GratisGIS
   connections...`. The row should show the portal and a signed-in
   state. If anything later fails with "Your session has expired",
   come back here and sign in again; that message is honest, the
   session really did lapse.
3. **Know where the log is.** If something fails, this file is what I
   need:

   ```
   %APPDATA%\QGIS\QGIS4\gratisgis\logs\plugin.log
   ```

   The last 40 lines are usually enough. A screenshot of the error box
   plus that tail is a complete bug report.

**Two things that are normal, not bugs:**

- **The demo wipes itself nightly at 04:00 UTC.** Anything you publish
  disappears at the reset. That is convenient here: no cleanup needed.
- **Menu items never refuse to open.** There is no "select a layer
  first" popup. If a dialog has nothing to work with, its dropdown says
  so, for example `(no portal-backed layers in project)`. That is the
  intended empty state.

---

## Test 1. Search panel (2 min)

This is the one I just changed, so it is worth confirming first.

1. `Plugins > GratisGIS > Open GratisGIS search...`
2. Set **Type** to `Basemap`, click **Search**.
3. **Double-click "Open Street Map".**

**Expect:** the basemap is added to the canvas and draws.
*(Before 0.2.5 this said "the QGIS plugin doesn't yet open this type".)*

4. Set **Type** to `Data layer`, click **Search**, double-click
   **"Randolph County parcels"**.

**Expect:** parcels draw.

Right-click the layer and pick **Zoom to Layer**. It should land on
Randolph County, not the whole world. *(New in 0.2.10. Tile-based
layers cannot work out their own extent, so the portal's is carried
along with the layer.)*

5. Set **Type** to `Tile layer`, search, double-click **"WV lidar
   terrain hillshade (terrain, 1m)"**.

**Expect:** the hillshade draws. `Zoom to Layer` on this one still
goes to the whole world, and that is expected for now: the portal does
not yet record an extent for raster/tile items, so there is nothing to
carry. Data layers (step 4) do. Pan to Randolph County to see it.

---

## Test 2. Item properties (1 min)

Run this from the search panel you just used.

1. **Right-click** any result.

**Expect:** an "Item properties" window with title, type, description,
tags, access, owner, dates and the item id. Read-only, one **Close**
button.

---

## Test 3. Publish a vector layer (10 min)

The biggest untested flow. You need a small layer to publish.

### Make a throwaway layer

1. `Layer > Create Layer > New GeoPackage Layer...`
2. File name: anywhere, call it `qgis_test`. Geometry type
   **Polygon**. CRS **EPSG:4326**.
3. Add one text field: name `label`, type `Text`. Click **OK**.
4. The new empty layer appears. Click the **pencil** (Toggle Editing),
   draw **2 or 3 polygons** anywhere, type any label for each, then
   click **Save Edits** and turn editing off.

### Publish it

5. `Plugins > GratisGIS > Publish layer to GratisGIS...`  *(or the
   toolbar, new in 0.4.0)*
6. **Layer:** pick `qgis_test`. Note the list now holds rasters too.
   **Portal:** the GratisGIS connection.
7. **Title** auto-fills from the layer name. Leave or change it.
8. Leave **Access** as `Private (only you)`.
9. Look at the **Pre-flight checks** list. For this layer it should say
   `All checks passed.`
10. Click **Publish**.

**Expect, in order:** the label cycles through "Exporting layer to
GeoPackage...", "Uploading to portal (stage)...", "Creating portal
item...", then a progress bar showing the import. Finally a
**"Published"** box:

```
Layer published successfully.

Inserted: 3
Item id: <uuid>
```

**Note:** the layer is *not* added to your canvas. That is intended.

11. **Verify it landed.** In the Browser panel, right-click
    `GratisGIS > GratisGIS > My Content` and Refresh, expand
    `Data layers`. Your new item should be there. Drag it to the canvas
    and confirm your polygons draw.
12. **Zoom to Layer** on it. It should frame your polygons, not the
    planet. This is the case the extent fix exists for: a layer you
    just made from three shapes is exactly when you want to look at
    what you published.

**Worth trying deliberately:** publish a layer with **no CRS set** and
confirm pre-flight blocks it with "Layer has no CRS defined."

---

## Test 4. Clone a layer for offline use (5 min)

Test 5 builds directly on this one, so do them together if you can.

1. First put a portal data layer on the canvas: Browser tree >
   `Org Content > Data layers`, expand **Trails**, drag its sublayer to
   the canvas. *(Trails is small, 43 features.)*
2. `Plugins > GratisGIS > Clone layer for offline use...`
3. **Layer:** pick the Trails layer. **Portal:** your connection.
   *(Any layer from the tree qualifies now. This is the fix worth
   confirming, and it took two goes: the dropdown said `(no
   portal-backed layers in project)` for anything spatial, first
   because the dialog only recognised the plain-table URI shape, and
   then because it still rejected the layer on its class before
   reading the URI at all.)*
4. Click **Choose directory...**, pick anywhere writable.
5. **File name** auto-fills. Leave it. Do not type `.gpkg`, it is added
   for you.
6. Pre-flight should be clean. Click **Clone**.

**Expect:** an indeterminate progress bar, then a **"Cloned"** box
naming the feature count and full path, and a new layer in your project
called **"Trails (offline)"** that draws.

7. **Run it a second time with the same name.** You should get an
   **"Overwrite?"** prompt, which now also tells you the old copy is
   open here and will be reloaded. Say Yes and confirm it still works,
   and that you end up with one "Trails (offline)" layer rather than
   two. *(Windows will not let an open file be replaced, so this
   failed with "Access is denied" until 0.2.11. The old copy is closed
   first now.)*

   **Also worth trying:** start editing the offline layer (pencil on,
   move something, do NOT save), then re-clone over it. It should
   refuse with "Unsaved edits" rather than discarding your work.

**Keep the "Trails (offline)" layer in your project.** Test 5 edits it.

---

## Test 5. Sync an offline clone back to the portal (10 min)

**Rewritten in 0.3.0.** The old version told you not to save your
edits, which was backwards. Now it is the opposite: **save normally**,
and only saved work is sent.

The round trip is clone (Test 4), edit the clone, sync. The clone knows
where it belongs because the plugin records the portal, item and layer
inside the GeoPackage, so a copy you moved or emailed still syncs to
the right place.

### Edit the clone

1. Do **Test 4** first. Edit the **"Trails (offline)"** layer it
   produced, not the layer you cloned FROM. (The tree layer draws as
   vector tiles, which QGIS cannot edit at all; the dialog says so.)
2. Click the **pencil**, then make a few edits: move a vertex, change
   an attribute, add a feature, delete one.
3. **Click Save Layer Edits and turn editing off.** This is the change
   worth confirming. Save as many times as you like along the way.

**Bonus, and the real point:** close QGIS entirely, reopen it, and add
the offline GeoPackage back to a project. Your pending changes should
still be there in step 5. They live in the file, not in a QGIS buffer.

### Sync

4. `Plugins > GratisGIS > Sync layer with GratisGIS...`
5. **Layer:** `Trails (offline)`. **Portal:** your connection.
6. Read the summary and the change list. It should match what you did.
7. Click **Sync**.

**Expect:** a **"Synced"** box: `N change(s) sent to the portal.`

8. **Verify:** refresh the Browser tree, re-add the layer, and confirm
   your edits are there.
9. **Open the dialog again.** It should now show nothing pending: the
   clone and the portal agree.

### Worth trying deliberately

- **Leave edits unsaved** and open the dialog. It should tell you to
  save first rather than sending half your work.
- **The conflict path.** Edit a feature in your clone and save. Then
  change the *same* feature on the portal (in the web app). Now sync.
  You should get a warning naming the conflict and offering
  **Overwrite with mine** / **Skip those, send the rest** / Cancel.
  This is the case that used to overwrite silently.
- **Open the dialog with only a vector-tile layer** in the project. The
  dropdown should read `(no editable portal layers in project)` and
  point you at the clone flow.

---

## Test 6. Publish a raster from your map (10 min)

**Rewritten in 0.4.0.** There is no separate raster menu entry any
more, and no file hunting: the raster on your canvas is in the list.

1. Get a small GeoTIFF onto your canvas. If you have nothing handy,
   make one: right-click any raster in QGIS > `Export > Save As...` >
   format `GeoTIFF`, shrink the resolution so it stays a few MB, and
   let QGIS add the result to your project.
2. `Plugins > GratisGIS > Publish layer to GratisGIS...`
3. **Layer:** your GeoTIFF should be in the list, alongside the vector
   layers. Pick it.

**This is the point of the change.** You should not have to know where
the file is, and you should not have to pick a different menu item
because it is a raster rather than a vector.

4. **Title** auto-fills. **Portal:** your connection. Leave Access as
   Private.
5. Pre-flight will show a **warning** for GeoTIFF: "This format needs
   server-side conversion to PMTiles..." Expected, does not block.
6. Click **Publish**.

**Expect:** a progress bar that moves during the upload, then a
**"Published"** box with the item id and a note that conversion is
queued.

7. **Wait a few minutes**, then refresh `My Content > Tile layers` in
   the Browser tree and drag the new item to the canvas. It should
   draw.

### Worth trying deliberately

- **A layer that cannot be published.** Add a basemap (or any XYZ / WMS
  layer) and open the dialog. It should be **listed** and marked
  `(cannot be published)`, and selecting it should explain that it
  streams from a web service and suggest exporting it first. It should
  not silently vanish from the list.
- **The same for a portal layer** you dragged from the Browser tree.
  It is read straight from the portal, so there is no local file.
- **"Choose a file instead..."** for a GeoTIFF that is NOT in your
  project. That is the old flow, kept as the escape hatch.
- **Cancel** during a large upload: expect "Publish cancelled." and no
  half-made item left on the portal.

---

## Test 7. Publish the project as a map (5 min)

1. Build a small project: add 2 or 3 **portal** layers from the Browser
   tree, plus one basemap.
2. `Plugins > GratisGIS > Publish current project as GratisGIS map...`
3. Wait for "Checking which layers are on the portal..." to finish.
4. Read both lists. Portal-backed layers appear under **"Layers
   included in the map"**; anything local appears under **"Layers not
   on the portal"** with a reason.
5. **Map title** defaults to the project title. Click **Publish**.

**Expect:** a **"Published"** box with the map item id.

6. **Verify:** open that map item in the portal web app and confirm the
   layers and the viewport match what you had in QGIS.

**Also worth testing:** add a plain local file layer (a shapefile from
disk) and confirm it lands in the skipped list with the explanation
about publishing it first, and that the per-row **"Publish as data
layer..."** button opens the publish dialog with that layer already
selected.

---

## Test 8. Sign out and back in (3 min)

This exercises the credential lifecycle, which is easy to get wrong and
invisible until it breaks.

1. `Plugins > GratisGIS > Manage GratisGIS connections...`
2. **Sign out.**
3. The Browser tree should refresh **on its own** and the connection
   should show a single message, "No saved sign-in for this
   connection.", in plain black text. No private or org titles should
   remain listed, and nothing should be red.
4. A **private raster** already on the canvas should stop drawing once
   you pan somewhere it has not already fetched. *(This is the one that
   used to keep working: its key is held by GDAL, not by the QGIS
   password store.)*
5. Try to add a private layer from the tree. You should not be able to,
   and you should **not** see an "Authentication Manager" error.
6. **Sign in** again. The tree should refresh on its own.
7. Re-add a **private** layer and confirm it draws.
8. **The one most worth checking:** a layer that was already on the
   canvas from before the sign-out should start drawing again without
   being removed and re-added. That is the reason sign-out now empties
   the stored credential rather than deleting it.

If step 8 fails, the credential entry is being replaced rather than
reused, and I want the log.

---

## Test 9. Reproduce the freeze on purpose (10 min)

**This one is meant to fail.** It is the hang that needs Task Manager,
issue #24, and the goal of this run is not a working plugin, it is a
stack trace. Save any work in other QGIS windows first.

Setup, and every step matters:

1. **Set a master password** on the QGIS auth database if you have not:
   *Settings > Options > Authentication*. Do **not** tick the option to
   store it in your password manager, or the prompt this test needs
   never appears.
2. Sign in, add **three or four private or org-shared portal layers**
   to a project, and save it.
3. **Sign out** of the connection.
4. **Fully quit and restart QGIS.** Easy to skip and it invalidates the
   run: entering the master password once unlocks the database for the
   rest of that session.

Then open that project from *Project > Recent Projects*.

What to record either way:

- **If it freezes:** wait at least 15 seconds before killing it. The
  watchdog writes its dump at 10. Then, while it is still hung, follow
  the native-stack steps in `docs/diagnosing-a-freeze.md` if you can.
  Send me the `freeze-*.txt` file and `plugin.log`.
- **If it does not freeze:** that is a real result too, and worth as
  much. Send `plugin.log`. The line `project read starting; auth
  database is ...` tells me whether the conditions were actually met,
  which is the thing I cannot tell from "it worked".

Either way I want to know whether a master-password prompt appeared,
how many times, and whether the layers drew.

---

## Release checks for 1.1.0 (new features, no earlier test covers them)

Run these once on the release candidate, before the plugin goes to the
catalog.

1. **Publish (labels, scale range, camera).** Publish a project that has a
   layer with simple field labels turned on and a layer with a visibility
   scale range (and a label scale range). Open the published map in the
   portal and confirm the camera is where QGIS showed it (not the world
   view), the labels appear, the layer only draws inside its scale range,
   and the sharing choices read Private, Your organization and Public.
2. **Browse by group.** In the Browser panel, open a connection's **Groups**
   folder. It should list only the groups you belong to, and each group
   should list the layers, maps and basemaps shared with it, in the usual
   type folders. Add one layer from a group to the canvas.
3. **Only mine.** In the search panel tick **Only mine**: only items you own
   remain. Untick it and the others return. Sign out of another
   connection and confirm its old results are gone.
4. **Long folders.** Open a folder or search with more than 200 items: all
   of them list, and a folder that is still cut short says so on its last
   row.
5. **Restore to a time.** Right-click a portal data layer and choose
   **Restore to a time...**. With restore switched on in the portal and
   your account allowed, the portal's restore page for that layer opens.
   With it off, or with an account that may not restore, the plugin says
   so instead of opening anything.

6. **What uses this.** Right-click a data layer, map, tile layer, basemap or
   service and choose **What uses this...**. A map also names the data
   collections that follow it (an editor sees that line, a viewer does not).
7. **Publish to a group.** Needs portal 2.7.0 or later. In the publish layer
   dialog tick a group and publish: the item appears in the group. Untick
   everything: nothing is shared. In Publish map choose Private and tick a
   group: if a layer is private and not shared with that group you are
   asked first (default No). Try Your organization with a private layer:
   a "Not done" line explains why.
8. **Update a map.** Publish map, **Update an existing map instead...**, pick
   a map you own. Restyle a layer and add a new one: the portal map keeps
   its old styling and pop-ups and the new layer is on top. Removing a
   layer that has a field mark, or updating a map that data collections
   follow, asks first (default No). Edit the map on the portal between
   opening the dialog and pressing Update: nothing is written and it says
   so.
9. **Sharing... keeps what it could not see.** On an item shared with a group
   you are not in, open Sharing... and save: that share is still there.
   Re-sharing with a group that had edit permission keeps edit.

10. **Right-click actions and Open in portal.** Right-click an item in the
    Browser tree and in the search results: the same actions appear in both,
    including **Open in portal**.
11. **Update map preview.** In Publish map, **Update an existing map instead...**
    shows what it will do before anything is written; **Update from QGIS
    project** does the update. Nothing is written if you cancel at the
    preview.
12. **Sharing window with many groups.** Open **Sharing...** on an item in a
    portal where you are in hundreds of groups: the window stays quick, and
    sharing a map with a group asks first if its layers are not shared with
    that group.
13. **Publish report.** Publish a map where a layer has a label expression or
    rule-based labels: the report says how many layers need a look, and
    **Save report** writes a text file. With nothing to report, the quiet
    "Published" notice is unchanged.
14. **Open a portal map with a filter, zoom limits and a date-range color.**
    In QGIS, open it: the layer's filter limits what draws (the portal map
    is not changed), zoom limits become scale limits, and the notice lists
    only what stays in the portal.

The full step-by-step sheet for 2 to 9 is in the project plan folder
(plan/qgis/parity-test-sheet.md).

---

## What to send me if something fails

1. A screenshot of the error box (the exact wording matters).
2. The last ~40 lines of:
   `%APPDATA%\QGIS\QGIS4\gratisgis\logs\plugin.log`
3. Any `freeze-*.txt` in that same folder, if QGIS locked up.
4. Which test number and step.

That is enough for me to reproduce almost anything without guessing.

---

## Known gaps (expected, not bugs)

- **Layers added from the Browser tree cannot be edited in place.**
  Spatial data draws as vector tiles, which QGIS treats as a read-only
  rendering format. Clone it (Test 4) and edit the clone (Test 5).
- **Private non-spatial tables do not draw.** Tables with no geometry
  render through a public-only surface, so a private one lists but
  stays empty. Clone it to work with it.
- **The publish dialogs do not add the layer to your canvas** on
  success. Only the clone dialog does.
- **The project-publish dialog has no Access setting.** The new map
  item takes the portal's default access.
- **Raster and tile layers still zoom to the whole world.** The portal
  does not record an extent for that item type yet, so they have none
  to carry. Data layers do. Portal-side fix, not a plugin one.
- **Two contour layers on the demo are genuinely empty** (0 features),
  so they correctly draw nothing: "Contour lines (Elkins 2018 Lidar
  elevation (2m))" and "outlines".
