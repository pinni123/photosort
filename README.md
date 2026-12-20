# PhotoSort

Straightens photos, removes unwanted background objects, and sorts every photo into
**Keep (green) / Not sure (yellow) / Trash (red)**. Only green photos are saved to USB.
Your original photos are never changed.

## How to use

1. **Choose photo folder** and pick what to do (straighten, remove "umbrella, person, ..." from the background).
2. Press **Start**. The edited copies go into a new folder next to yours, named "<your folder> - PhotoSort".
   You can stop at any time and continue later ("Open an earlier job").
3. Review:

   | Key | What it does |
   |---|---|
   | Left / Right arrows | previous / next photo |
   | ENTER | move up: Trash -> Not sure -> Keep |
   | BACKSPACE | move down: Keep -> Not sure -> Trash |
   | hold SPACE | show the original (before edits) |
   | Y | jump to the next "not sure" photo |

4. When there are no yellow photos left, plug in a USB stick (32 GB or smaller). The app asks if you want
   to save to it. You can rename the USB and fill in the photographer and customer info. That info is saved
   on the USB as "IF FOUND - CONTACT INFO.txt". The photographer info is remembered for next time.

## Quality

- Full resolution is kept. Straightening trims the edges slightly (the minimum needed).
- Photos that need no edits are copied byte-for-byte.
- Edited photos are saved as high-quality JPEG (95, full color detail) with the camera info and color profile kept.
- Object removal only changes the area around the removed object. Every other pixel stays identical.
- Objects bigger than 1/4 of the photo are never removed, to protect the main subject.

Recognized objects: person, umbrella, car, chair, bench, bottle, cup, bag, bicycle, dog, cat, bird, potted plant,
table, couch, tv, phone, and the other standard household and street objects.

## One-time setup: getting the .exe (about 15 minutes)

The Windows installer is built for free by GitHub.

1. Create a free account at github.com.
2. Click **+** then **New repository**. Name it `photosort` and set it to **Private**.
3. Click **uploading an existing file** and drag in everything from this folder, including the hidden
   `.github` folder. Click **Commit changes**.
4. Go to the **Releases** section, then **Create a new release**. Type the tag `v1.0.0` and click **Publish**.
5. Open the **Actions** tab. The build runs for about 10 to 15 minutes.
   When it's done, `PhotoSort-Setup-1.0.0.exe` appears on the Release page. Download it and run it.

Windows may warn "unknown publisher" the first time. Click **More info -> Run anyway**.
A code-signing certificate removes this warning (optional).

## Updates

To ship an update, change the code (or have Claude change it), upload the changed files, and publish a new
release with a higher number (`v1.0.1`, `v1.1.0`, ...). GitHub builds the new installer, and the app shows
a blue "new version available" bar next time it opens. Running the new installer updates the app in place.

Note: for the update bar to work with a **Private** repository, the repository must be public, or you can
just download new versions from the Releases page yourself.

## Speed

- With a graphics card (any NVIDIA, AMD or Intel card, used automatically): about 1-3 seconds per photo
  when removing objects.
- Without one: about 5-15 seconds per photo when removing objects. 1,000 photos can run overnight.
- Straighten + sort only (no removal): well under a second per photo either way.

## Credits

AI models: YOLOX (Megvii, Apache-2.0) for finding objects, LaMa (Samsung AI, Apache-2.0, OpenCV Zoo build)
for erasing. Both are free for business use.
