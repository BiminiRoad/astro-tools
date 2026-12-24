import os
import subprocess
from pathlib import Path

# --- UPDATED CONFIGURATION ---
# External source for raw frames
RAW_BASE = "/Volumes/Main_4TB/AstroLibrary/CallibrationFrames"
# Internal destination for high-speed master loading
INTERNAL_MASTERS = os.path.join(Path.home(), "AstroLibrary/Masters")

def select_from_list(items, label):
    if not items:
        print(f"Error: No {label} found in {RAW_BASE}")
        exit()
    print(f"\n--- {label.upper()} SELECTION ---")
    for i, item in enumerate(sorted(items), 1):
        print(f"{i}. {item}")
    choice = int(input(f"Select {label} (1-{len(items)}): "))
    return sorted(items)[choice-1]

# 1. Discovery Phase
cameras = [d for d in os.listdir(RAW_BASE) if os.path.isdir(os.path.join(RAW_BASE, d))]
selected_camera = select_from_list(cameras, "Camera")

camera_path = os.path.join(RAW_BASE, selected_camera)
years = [d for d in os.listdir(camera_path) if os.path.isdir(os.path.join(camera_path, d))]
selected_year = select_from_list(years, "Year")

# 2. Build the PixInsight JavaScript (PJSR)
target_raw_dir = os.path.join(camera_path, selected_year)
js_content = """// PJSR Script for M4 Pro Internal Integration
function integrate(files, out) {
    var P = new ImageIntegration;
    P.images = files.map(f => [true, f, ""]);
    P.combination = ImageIntegration.prototype.Average;
    P.normalization = ImageIntegration.prototype.NoNormalization; // Essential for Darks/Bias
    P.rejection = ImageIntegration.prototype.WinsorizedSigmaClip;
    P.rejectionNormalization = ImageIntegration.prototype.NoNormalization;
    
    console.writeln("\\n>>> Saving Master to Internal SSD: " + out);
    P.executeGlobal();
    
    var window = ImageWindow.activeWindow;
    window.saveAs(out, false, false, true, false);
    window.forceClose();
}
"""

# Scan raw folders and prepare internal output paths
for type_dir in ['darks', 'biases']:
    raw_type_path = os.path.join(target_raw_dir, type_dir)
    if not os.path.exists(raw_type_path): continue
    
    # Ensure internal output directory exists
    internal_out_dir = os.path.join(INTERNAL_MASTERS, selected_camera, selected_year, type_dir)
    os.makedirs(internal_out_dir, exist_ok=True)
    
    # Handle biases (no subfolders) vs darks (with subfolders)
    if type_dir == 'biases':
        # Biases are directly in the biases/ folder, not in subfolders
        fits = [os.path.join(raw_type_path, f) for f in os.listdir(raw_type_path) 
                if f.lower().endswith('.fit')]
        
        if len(fits) >= 3:
            out_path = os.path.join(internal_out_dir, "master_BIAS.xisf")
            js_content += f'\nintegrate({str(fits).replace("'", '"')}, "{out_path}");'
    else:
        # Darks have subfolders for each exposure time
        for exp_dir in os.listdir(raw_type_path):
            raw_exp_path = os.path.join(raw_type_path, exp_dir)
            if not os.path.isdir(raw_exp_path): continue # Skips .DS_Store
            
            fits = [os.path.join(raw_exp_path, f) for f in os.listdir(raw_exp_path) 
                    if f.lower().endswith('.fit')]
            
            if len(fits) >= 3:
                type_label = type_dir.upper().rstrip('S') # DARKS -> DARK
                # This saves the .xisf directly to your internal SSD
                out_path = os.path.join(internal_out_dir, f"master_{type_label}_{exp_dir}.xisf")
                js_content += f'\nintegrate({str(fits).replace("'", '"')}, "{out_path}");'

with open("auto_integrate.js", "w") as f: f.write(js_content)

# 3. Execution
print(f"\n[M4 Pro] Processing {selected_camera} {selected_year} to internal SSD...")
subprocess.run(["/Applications/PixInsight/PixInsight.app/Contents/MacOS/PixInsight", "-n", "-r=auto_integrate.js", "--force-exit"])
