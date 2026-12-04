import { useQueryClient } from "@tanstack/react-query";
import { ImagePlus, Sparkles, Upload, Utensils } from "lucide-react";
import { useEffect, useRef, useState, type FormEvent } from "react";
import { createPortal } from "react-dom";

import { fittedPhoto, photoSource, useAct, useDrawingAvailability, vita, type Settings } from "../api";
import { DRAWING_POLL_MS, drawingFinished, drawingStage } from "../drawings";
import { focusOnMount } from "../focus";
import { messageOf } from "../lib";
import { Dialog } from "./Dialog";
import { useToast } from "./Toasts";

/**
 * A food with no image of its own: its tile offers to upload a photo, or to have Luna Sentia's image model draw
 * one on this machine. Either is stored in Luna Visia (captioned and tagged) and shown on every entry of the food,
 * like update_food_image.
 */
export function AddFoodImage({ source, name, settings, className }: { source?: string | null; name: string; settings: Settings; className: string }) {
  const act = useAct();
  const toast = useToast();
  const client = useQueryClient();
  const input = useRef<HTMLInputElement>(null);
  const [busy, setBusy] = useState(false);
  const [choosing, setChoosing] = useState(false);
  const [drawing, setDrawing] = useState<{ id: string; status: string } | null>(null);
  const availability = useDrawingAvailability(choosing);
  const url = photoSource(source);

  const store = async (file: File | undefined) => {
    if (!file) return;
    setBusy(true);
    toast(`Storing the photo of ${name} in Luna Visia…`);
    const stored = await act(async () => {
      const photo = await fittedPhoto(file, settings.food_image_size, settings.food_photo_quality);
      await vita.addFoodImage(name, photo);
    }, `The photo of ${name} could not be stored in Luna Visia.`);
    setBusy(false);
    if (stored) toast(`${name} now shows your photo, saved in Luna Visia`);
  };

  const draw = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const details = String(new FormData(event.currentTarget).get("details") ?? "").trim();
    setChoosing(false);
    try {
      const started = await vita.drawFoodImage(name, details);
      setDrawing({ id: started.id, status: started.status });
      toast(`Luna's image model is drawing ${name}; it takes a few minutes and you can keep using Vita`);
    } catch (failure) {
      toast(messageOf(failure, `${name} could not be drawn.`));
    }
  };

  // Follow the drawing until it is stored or fails; the page then shows the new image.
  useEffect(() => {
    if (!drawing) return;
    const timer = window.setInterval(async () => {
      try {
        const state = await vita.foodImageDrawing(drawing.id);
        if (!drawingFinished(state.status)) {
          setDrawing({ id: drawing.id, status: state.status });
          return;
        }
        setDrawing(null);
        if (state.status === "done") {
          toast(`${name} now shows the picture Luna drew, saved in Luna Visia`);
          void client.invalidateQueries({ predicate: ({ queryKey }) => queryKey[0] !== "session" && queryKey[0] !== "recommendations" });
        } else {
          toast(state.error || `${name} could not be drawn.`);
        }
      } catch (failure) {
        setDrawing(null);
        toast(messageOf(failure, `Lost track of the picture of ${name}; it may still appear once drawn.`));
      }
    }, DRAWING_POLL_MS);
    return () => window.clearInterval(timer);
  }, [drawing?.id, name, client, toast]);

  const working = busy || drawing !== null;
  const label = drawing ? `Luna is ${drawingStage(drawing.status)} the picture of ${name}` : `Add an image of ${name}`;
  // A check that failed (an older backend without drawings, or one that is restarting) says so, not "Checking" forever.
  const check = availability.isError
    ? { available: false, reason: "Luna could not check its image model; reload the page, or try again in a minute." }
    : availability.data;

  return (
    <>
      <button className={`${className} vt-photo-add`} type="button" disabled={working} aria-busy={working}
        aria-label={label} title={drawing ? label : `Add an image of ${name}: your photo, or one Luna draws`} onClick={() => setChoosing(true)}>
        {url && <img src={url} alt="" loading="lazy" decoding="async" />}
        <span className="vt-photo-add-mark">{working ? <span className="lv-busy-dot" /> : <ImagePlus size={16} />}</span>
      </button>
      <input ref={input} type="file" hidden accept={settings.photo_upload_types.map((type) => `.${type}`).join(",")}
        onChange={(event) => { void store(event.target.files?.[0]); event.target.value = ""; }} />
      {choosing &&
        createPortal(
          <Dialog title={`An image of ${name}`} onClose={() => setChoosing(false)}>
            <div className="lv-form">
              <button className="lv-button" type="button" ref={focusOnMount}
                onClick={() => { setChoosing(false); input.current?.click(); }}>
                <Upload size={16} /> Upload a photo
              </button>
              <form className="lv-form vt-draw-form" onSubmit={draw}>
                <p className="vt-draw-note">
                  Or let Luna's own image model draw it on this machine, in a few minutes. It is saved in Luna Visia like a photo.
                </p>
                <label className="lv-field">
                  Describe the dish (optional)
                  <input className="lv-input" name="details" maxLength={300} placeholder="with raita, on a steel plate…" />
                </label>
                {check && !check.available && <p className="lv-alert lv-alert-error">{check.reason}</p>}
                <button className="lv-button lv-button-primary" type="submit" disabled={!check?.available}>
                  <Sparkles size={16} /> {check ? "Draw it" : "Checking the image model…"}
                </button>
              </form>
            </div>
          </Dialog>,
          document.body,
        )}
    </>
  );
}

/** A food photo that opens large on click, or a plain tile when there is none or it cannot be loaded. */
export function FoodPhoto({ source, name, className, emptyClass }: { source?: string | null; name: string; className: string; emptyClass: string }) {
  const [failed, setFailed] = useState(false);
  const [zoomed, setZoomed] = useState(false);
  const url = photoSource(source);
  if (!url || failed) {
    return (
      <span className={emptyClass}>
        <Utensils size={20} />
      </span>
    );
  }
  return (
    <>
      <button className={`${className} vt-photo-zoom`} type="button" aria-label={`Zoom the photo of ${name}`} onClick={() => setZoomed(true)}>
        <img src={url} alt="" loading="lazy" decoding="async" onError={() => setFailed(true)} />
      </button>
      {zoomed &&
        createPortal(
          <Dialog title={name} size="large" onClose={() => setZoomed(false)}>
            <img className="vt-photo-large" src={photoSource(source, true)} alt={name} decoding="async" />
          </Dialog>,
          document.body,
        )}
    </>
  );
}
