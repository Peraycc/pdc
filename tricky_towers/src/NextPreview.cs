using System;
using System.Collections.Generic;
using HarmonyLib;
using UnityEngine;
using UnityEngine.UI;

namespace PurBridge
{
    /// <summary>
    /// Окно «следующий блок»: если следующим будет бочка или пушка (Barrel.PendingFor), вместо картинки
    /// квадрата O рисуем бочку/пушку. Сам блок в окне — UI-объект «BRICK_O_…_PREVIEW», его графику прячем
    /// и вешаем поверх свой Image, вписанный в тот же прямоугольник.
    /// </summary>
    internal static class NextPreview
    {
        private class View
        {
            public object Obj;
            public GameObject Shown;                        // превью, на котором сейчас наша картинка
            public readonly List<Behaviour> Hidden = new List<Behaviour>();
            public readonly List<Renderer> HiddenR = new List<Renderer>();
            public GameObject Overlay;
            public Image Img;
            public SpriteRenderer Sr;
            public Barrel.Kind Kind;
        }

        private static readonly List<View> Views = new List<View>();
        private static readonly List<object> Controllers = new List<object>(); // NextBrickController: модель NEXT_BRICK ↔ gameData
        private static string _note;

        public static void Bind(Harmony h)
        {
            try
            {
                var t = AccessTools.TypeByName("NextBrickView");
                if (t == null) { _note = "NextBrickView not found"; return; }
                foreach (var c in t.GetConstructors())
                    h.Patch(c, postfix: new HarmonyMethod(typeof(NextPreview), "CtorPostfix"));
                var sg = AccessTools.Method(AccessTools.TypeByName("NextBrickController"), "SetGameData");
                if (sg != null) h.Patch(sg, postfix: new HarmonyMethod(typeof(NextPreview), "ControllerPostfix"));
                else _note = "NextBrickController.SetGameData not found";
            }
            catch (Exception e) { _note = "hook: " + e.Message; Plugin.Log.LogWarning("[preview] " + e.Message); }
        }

        private static void CtorPostfix(object __instance)
        {
            Views.Add(new View { Obj = __instance });
        }

        private static void ControllerPostfix(object __instance)
        {
            if (!Controllers.Contains(__instance)) Controllers.Add(__instance);
            if (Controllers.Count > 16) Controllers.RemoveAt(0);
        }

        /// <summary>Окно смотрит на модель NEXT_BRICK из GameModel, а не на gameData.nextBrick: связь — через контроллер.</summary>
        private static Barrel.Kind KindFor(object model)
        {
            var k = Barrel.PendingFor(model);
            if (k != Barrel.Kind.None || model == null) return k;
            foreach (var c in Controllers)
                if (ReferenceEquals(StateReader.F(c, "_nextBrickModel"), model))
                {
                    k = Barrel.PendingForData(StateReader.F(c, "_gameData"));
                    if (k != Barrel.Kind.None) return k;
                }
            return Barrel.Kind.None;
        }

        public static void LateUpdate()
        {
            for (int i = Views.Count - 1; i >= 0; i--)
            {
                var v = Views[i];
                try
                {
                    var container = StateReader.F(v.Obj, "_iconContainer") as GameObject;
                    if (container == null) { Restore(v); if (v.Overlay != null) UnityEngine.Object.Destroy(v.Overlay); Views.RemoveAt(i); continue; }
                    var model = StateReader.F(v.Obj, "_dataModel");
                    var kind = KindFor(model);
                    var cur = StateReader.F(v.Obj, "_currentBrickPreview") as GameObject;
                    bool want = kind != Barrel.Kind.None && cur != null && cur.activeInHierarchy;
                    if (!want) { Restore(v); continue; }
                    if (!ReferenceEquals(cur, v.Shown)) { Restore(v); Apply(v, cur); }
                    // игра могла включить графику обратно (анимация) — держим спрятанной
                    foreach (var g in v.Hidden) if (g != null && g.enabled) g.enabled = false;
                    foreach (var r in v.HiddenR) if (r != null && r.enabled) r.enabled = false;
                    if (v.Kind != kind || v.Img.sprite == null) SetKind(v, kind);
                    if (v.Overlay != null && !v.Overlay.activeSelf) v.Overlay.SetActive(true);
                }
                catch (Exception e) { _note = e.Message; }
            }
        }

        private static void Apply(View v, GameObject cur)
        {
            // наш оверлей остаётся ребёнком прошлого превью — его не прятать (в 0.18.1 после первого раза
            // он попадал в «спрятанные», и в окне оставался пустой фон)
            foreach (var g in cur.GetComponentsInChildren<Graphic>(true))
                if (g.enabled && !Ours(v, g.transform)) { g.enabled = false; v.Hidden.Add(g); }
            foreach (var r in cur.GetComponentsInChildren<Renderer>(true))
                if (r.enabled && !Ours(v, r.transform)) { r.enabled = false; v.HiddenR.Add(r); }
            if (v.Overlay == null)
            {
                v.Overlay = new GameObject("PurNextPreview", typeof(RectTransform));
                v.Img = v.Overlay.AddComponent<Image>();
                v.Img.preserveAspect = true;
                v.Img.raycastTarget = false;
            }
            v.Overlay.layer = cur.layer;
            if (cur.GetComponentInParent<Canvas>() == null && v.HiddenR.Count > 0)
            {
                if (v.Sr == null)
                {
                    var go = new GameObject("PurNextPreviewSprite");
                    go.transform.SetParent(v.Overlay.transform, false);
                    v.Sr = go.AddComponent<SpriteRenderer>();
                }
                v.Sr.gameObject.layer = cur.layer;
                int order = int.MinValue;
                foreach (var r in v.HiddenR) if (r != null) { v.Sr.sortingLayerID = r.sortingLayerID; order = Mathf.Max(order, r.sortingOrder); }
                v.Sr.sortingOrder = order == int.MinValue ? 0 : order + 1;
            }
            var rt = (RectTransform)v.Overlay.transform;
            rt.SetParent(cur.transform, false);
            rt.SetAsLastSibling();
            rt.anchorMin = rt.anchorMax = rt.pivot = new Vector2(0.5f, 0.5f);
            rt.anchoredPosition = Vector2.zero;
            rt.localScale = Vector3.one;
            v.Shown = cur;
            v.Kind = Barrel.Kind.None;
        }

        private static bool Ours(View v, Transform t)
        {
            if (v.Overlay == null) return false;
            for (; t != null; t = t.parent) if (t.gameObject == v.Overlay) return true;
            return false;
        }

        private static void SetKind(View v, Barrel.Kind kind)
        {
            var cur = v.Shown;
            var crt = cur != null ? cur.GetComponent<RectTransform>() : null;
            Vector2 box = crt != null ? crt.rect.size : new Vector2(100f, 100f);
            if (box.x < 1f || box.y < 1f) box = new Vector2(100f, 100f);
            // квадрат O = 2×2 клетки; бочка 1×2 — по высоте как он; пушка 2×4 — выше, но вписываем в 1.5 высоты
            float cell = Mathf.Min(box.x, box.y) / 2f;
            var rt = (RectTransform)v.Overlay.transform;
            if (kind == Barrel.Kind.Kaz)
            {
                v.Img.sprite = Cannon.ArtSprite(Cannon.Machine.Kaz);
                float w = Mathf.Min(cell * 3f, box.x * 1.5f);
                rt.sizeDelta = new Vector2(w, w * 2f / 3f);
            }
            else if (kind != Barrel.Kind.Barrel)
            {
                v.Img.sprite = Cannon.ArtSprite(Barrel.MachineOf(kind));
                float h = Mathf.Min(cell * 4f, box.y * 1.5f);
                rt.sizeDelta = new Vector2(h / 2f, h);
            }
            else
            {
                v.Img.sprite = Barrel.GetSprite();
                rt.sizeDelta = new Vector2(cell, cell * 2f);
            }
            if (v.Sr != null)
            {
                // превью без Canvas (спрайты): тот же размер через масштаб
                v.Img.enabled = false;
                v.Sr.sprite = v.Img.sprite;
                var b = v.Sr.sprite.bounds.size;
                float k = b.x > 0.0001f ? rt.sizeDelta.x / b.x : 1f;
                v.Sr.transform.localScale = new Vector3(k, k, 1f);
            }
            else v.Img.enabled = true;
            v.Kind = kind;
        }

        private static void Restore(View v)
        {
            if (v.Shown == null && v.Hidden.Count == 0 && v.HiddenR.Count == 0) return;
            foreach (var g in v.Hidden) if (g != null) g.enabled = true;
            foreach (var r in v.HiddenR) if (r != null) r.enabled = true;
            v.Hidden.Clear();
            v.HiddenR.Clear();
            if (v.Overlay != null) v.Overlay.SetActive(false);
            v.Shown = null;
            v.Kind = Barrel.Kind.None;
        }

        public static void Write(Json j)
        {
            j.Obj().P("views", Views.Count).P("controllers", Controllers.Count).P("note", _note).EndObj();
        }
    }
}
