import cv2
import numpy as np
import os

def apply_tone_curve(channel, in_points, out_points):
    """Applies a smooth cubic spline or piecewise linear tone curve to a channel."""
    x = np.array(in_points, dtype=np.float32)
    y = np.array(out_points, dtype=np.float32)
    # 256-entry lookup table
    lut = np.interp(np.arange(256), x, y)
    lut = np.clip(lut, 0, 255).astype(np.uint8)
    return cv2.LUT(channel, lut)

def add_vignette(img, intensity=0.35, radius_ratio=0.85):
    h, w = img.shape[:2]
    Y, X = np.ogrid[:h, :w]
    center_y, center_x = h / 2.0, w / 2.0
    dist = np.sqrt(((X - center_x) / (w / 2.0))**2 + ((Y - center_y) / (h / 2.0))**2)
    # Normalized mask
    vignette = 1.0 - intensity * np.clip((dist - (1.0 - radius_ratio)) / radius_ratio, 0.0, 1.0)**1.5
    vignette = np.dstack([vignette]*3).astype(np.float32)
    return np.clip(img.astype(np.float32) * vignette, 0, 255).astype(np.uint8)

def add_film_grain(img, intensity=12):
    """Adds subtle film grain weighted by midtones."""
    h, w, c = img.shape
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY).astype(np.float32) / 255.0
    # Grain is strongest in midtones (bell curve around 0.5)
    weight = 4.0 * gray * (1.0 - gray)
    weight = np.dstack([weight]*c)
    
    noise = np.random.normal(0, intensity, (h, w, c))
    grained = img.astype(np.float32) + noise * weight
    return np.clip(grained, 0, 255).astype(np.uint8)

def add_halation_glow(img, blur_ksize=35, intensity=0.15):
    """Adds vintage optical soft glow/halation around warm highlights."""
    # Isolate highlights
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    _, mask = cv2.threshold(gray, 180, 255, cv2.THRESH_BINARY)
    highlights = cv2.bitwise_and(img, img, mask=mask)
    # Tint highlights slightly warm/orange (BGR)
    tinted_hl = highlights.astype(np.float32)
    tinted_hl[:, :, 0] *= 0.7  # Blue down
    tinted_hl[:, :, 2] *= 1.2  # Red up
    tinted_hl = np.clip(tinted_hl, 0, 255).astype(np.uint8)
    
    bloom = cv2.GaussianBlur(tinted_hl, (blur_ksize, blur_ksize), 0)
    result = cv2.addWeighted(img, 1.0, bloom, intensity, 0)
    return result

def grade_vintage_classic_film(img):
    """
    Classic 1970s Kodachrome/Portra Film look:
    - Lifted matte blacks
    - Warm golden amber highlights
    - Muted, dusty blues
    - Rich warm terracotta red tones
    """
    b, g, r = cv2.split(img)
    
    # Red curve: boosts shadows slightly, enhances warm midtones & highlights
    r_graded = apply_tone_curve(r, [0, 40, 128, 200, 255], [20, 52, 142, 212, 248])
    
    # Green curve: subtle S-curve for rich earthy greens & skin tones
    g_graded = apply_tone_curve(g, [0, 50, 128, 200, 255], [16, 50, 130, 200, 242])
    
    # Blue curve: lifted in shadows (dusty blue-indigo shadows), subdued in highlights (golden warm sky/sunlight)
    b_graded = apply_tone_curve(b, [0, 45, 128, 200, 255], [32, 54, 116, 172, 215])
    
    merged = cv2.merge([b_graded, g_graded, r_graded])
    
    # Adjust saturation in HSV
    hsv = cv2.cvtColor(merged, cv2.COLOR_BGR2HSV).astype(np.float32)
    hsv[:, :, 1] = np.clip(hsv[:, :, 1] * 0.92, 0, 255) # slight desaturation for film feel
    vintage = cv2.cvtColor(hsv.astype(np.uint8), cv2.COLOR_HSV2BGR)
    
    # Add optical glow, vignette and subtle organic grain
    vintage = add_halation_glow(vintage, blur_ksize=45, intensity=0.18)
    vintage = add_vignette(vintage, intensity=0.30, radius_ratio=0.8)
    vintage = add_film_grain(vintage, intensity=10)
    
    return vintage

def grade_vintage_warm_nostalgia(img):
    """
    1980s Warm Nostalgia (Warm golden glow, slightly faded contrast, rich amber tint)
    """
    b, g, r = cv2.split(img)
    
    r_graded = apply_tone_curve(r, [0, 50, 128, 220, 255], [28, 68, 150, 225, 252])
    g_graded = apply_tone_curve(g, [0, 50, 128, 220, 255], [20, 56, 132, 208, 240])
    b_graded = apply_tone_curve(b, [0, 50, 128, 220, 255], [35, 50, 105, 160, 195])
    
    merged = cv2.merge([b_graded, g_graded, r_graded])
    merged = add_halation_glow(merged, blur_ksize=51, intensity=0.22)
    merged = add_vignette(merged, intensity=0.38, radius_ratio=0.75)
    merged = add_film_grain(merged, intensity=12)
    return merged

def grade_vintage_faded_retro(img):
    """
    Faded 90s Disposable Camera / Dusty Retro look
    - Highly lifted faded blacks
    - Lower overall contrast
    - Slightly muted palette with soft cyan/warm balance
    """
    b, g, r = cv2.split(img)
    
    r_graded = apply_tone_curve(r, [0, 60, 130, 210, 255], [38, 75, 140, 200, 235])
    g_graded = apply_tone_curve(g, [0, 60, 130, 210, 255], [35, 72, 135, 195, 230])
    b_graded = apply_tone_curve(b, [0, 60, 130, 210, 255], [45, 75, 130, 185, 220])
    
    merged = cv2.merge([b_graded, g_graded, r_graded])
    
    # Desaturate slightly
    hsv = cv2.cvtColor(merged, cv2.COLOR_BGR2HSV).astype(np.float32)
    hsv[:, :, 1] = np.clip(hsv[:, :, 1] * 0.82, 0, 255)
    vintage = cv2.cvtColor(hsv.astype(np.uint8), cv2.COLOR_HSV2BGR)
    
    vintage = add_vignette(vintage, intensity=0.28, radius_ratio=0.85)
    vintage = add_film_grain(vintage, intensity=14)
    return vintage

def grade_vintage_kodak_portra(img):
    """
    Kodak Portra 400 aesthetic:
    - Creamy warm highlights
    - Rich warm red/terracotta and wooden tones
    - Clean shadows with mild lift
    - Subtle fine grain, maintaining high crispness
    """
    b, g, r = cv2.split(img)
    
    r_graded = apply_tone_curve(r, [0, 48, 128, 208, 255], [14, 52, 138, 218, 252])
    g_graded = apply_tone_curve(g, [0, 48, 128, 208, 255], [10, 48, 128, 205, 246])
    b_graded = apply_tone_curve(b, [0, 48, 128, 208, 255], [18, 44, 112, 185, 228])
    
    merged = cv2.merge([b_graded, g_graded, r_graded])
    merged = add_vignette(merged, intensity=0.22, radius_ratio=0.88)
    merged = add_film_grain(merged, intensity=7)
    return merged

def grade_vintage_sepia_antique(img):
    """
    1950s/1960s Antique Warm Sepia / Duotone:
    - Warm monochrome sepia palette
    - Matte vintage tone curve
    """
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    # Sepia color matrix
    r = apply_tone_curve(gray, [0, 64, 128, 192, 255], [30, 95, 165, 220, 250])
    g = apply_tone_curve(gray, [0, 64, 128, 192, 255], [20, 75, 135, 190, 230])
    b = apply_tone_curve(gray, [0, 64, 128, 192, 255], [10, 45, 95, 145, 185])
    
    sepia = cv2.merge([b, g, r])
    # Blend slightly with original for muted vintage color look
    blended = cv2.addWeighted(img, 0.25, sepia, 0.75, 0)
    blended = add_vignette(blended, intensity=0.35, radius_ratio=0.8)
    blended = add_film_grain(blended, intensity=12)
    return blended

def main():
    base_dir = os.path.dirname(os.path.abspath(__file__))
    input_path = os.path.join(base_dir, "images", "IMG_20260618_173426.jpg")
    out_dir = os.path.join(base_dir, "images")
    
    img = cv2.imread(input_path)
    if img is None:
        print("Failed to load image.")
        return
    
    np.random.seed(42)
    
    # 1. Master Classic Vintage Film (Golden 70s Kodachrome / 35mm Film)
    vintage_classic = grade_vintage_classic_film(img)
    cv2.imwrite(os.path.join(out_dir, "IMG_20260618_173426_vintage.jpg"), vintage_classic, [cv2.IMWRITE_JPEG_QUALITY, 98])
    cv2.imwrite(os.path.join(out_dir, "IMG_20260618_173426_vintage_classic_film.jpg"), vintage_classic, [cv2.IMWRITE_JPEG_QUALITY, 98])
    
    # 2. Kodak Portra 400 (Crisp & warm film look)
    vintage_portra = grade_vintage_kodak_portra(img)
    cv2.imwrite(os.path.join(out_dir, "IMG_20260618_173426_vintage_portra.jpg"), vintage_portra, [cv2.IMWRITE_JPEG_QUALITY, 98])
    
    # 3. Warm Nostalgia (Warm 80s Sunset Golden Hour Film)
    vintage_warm = grade_vintage_warm_nostalgia(img)
    cv2.imwrite(os.path.join(out_dir, "IMG_20260618_173426_vintage_warm_nostalgia.jpg"), vintage_warm, [cv2.IMWRITE_JPEG_QUALITY, 98])
    
    # 4. Faded Retro (90s Matte Faded Disposable Film)
    vintage_faded = grade_vintage_faded_retro(img)
    cv2.imwrite(os.path.join(out_dir, "IMG_20260618_173426_vintage_faded_retro.jpg"), vintage_faded, [cv2.IMWRITE_JPEG_QUALITY, 98])
    
    # 5. Antique Sepia
    vintage_sepia = grade_vintage_sepia_antique(img)
    cv2.imwrite(os.path.join(out_dir, "IMG_20260618_173426_vintage_antique_sepia.jpg"), vintage_sepia, [cv2.IMWRITE_JPEG_QUALITY, 98])
    
    print("Successfully processed all vintage color grading variations!")

if __name__ == "__main__":
    main()
