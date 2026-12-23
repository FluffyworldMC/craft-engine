#!/usr/bin/env python3
"""Simple Windows GUI for creating a CraftEngine lite resource pack."""
import os
import sys
import subprocess
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from make_lite_pack import default_output, run


def enable_dpi_awareness():
    if sys.platform != "win32":
        return
    try:
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass


class LitePackApp:
    def __init__(self, root, initial_path=None):
        self.root = root
        self.input_path = None
        self.output_path = None
        self.running = False
        self.last_directory = None
        self.progress_percent = 0
        self.worker_result = None
        self.worker_error = None

        root.title("CraftEngine Lite Pack")
        root.geometry("760x560")
        root.minsize(680, 520)

        style = ttk.Style(root)
        for theme in ("vista", "clam"):
            if theme in style.theme_names():
                style.theme_use(theme)
                break

        main = ttk.Frame(root, padding=16)
        main.pack(fill="both", expand=True)
        main.columnconfigure(0, weight=1)

        ttk.Label(main, text="CraftEngine Lite Pack", font=("Tahoma", 16, "bold")).grid(row=0, column=0, sticky="w")
        ttk.Label(
            main,
            text="ลดขนาด texture สำหรับผู้เล่น RAM น้อย โดยยังคง animation และโครงสร้าง pack เดิม",
            font=("Tahoma", 9),
        ).grid(row=1, column=0, sticky="w", pady=(2, 12))

        input_frame = ttk.LabelFrame(main, text=" 1. อัปโหลด Resource Pack (.zip) ", padding=10)
        input_frame.grid(row=2, column=0, sticky="ew")
        input_frame.columnconfigure(0, weight=1)

        self.input_var = tk.StringVar()
        ttk.Entry(input_frame, textvariable=self.input_var, state="readonly").grid(row=0, column=0, sticky="ew", padx=(0, 8))
        self.upload_button = ttk.Button(input_frame, text="อัปโหลด Pack ZIP", command=self.choose_file, width=20)
        self.upload_button.grid(row=0, column=1)

        self.output_var = tk.StringVar(value="Output จะถูกสร้างไว้โฟลเดอร์เดียวกับไฟล์ pack ที่อัปโหลด")
        ttk.Label(input_frame, textvariable=self.output_var, foreground="#555555", wraplength=640).grid(
            row=1, column=0, columnspan=2, sticky="w", pady=(8, 0)
        )

        option_frame = ttk.LabelFrame(main, text=" 2. ตัวเลือก Lite Pack ", padding=10)
        option_frame.grid(row=3, column=0, sticky="ew", pady=(12, 0))
        option_frame.columnconfigure(0, weight=1)
        size_row = ttk.Frame(option_frame)
        size_row.grid(row=0, column=0, sticky="ew")
        self.size_var = tk.StringVar(value="256")
        self.size_box = ttk.Combobox(
            size_row, textvariable=self.size_var, values=("512", "384", "256", "192", "128"), width=8, state="normal"
        )
        self.size_box.grid(row=0, column=0, sticky="w")
        ttk.Label(size_row, text="px  (256 = แนะนำ/ปลอดภัย, 128 = เบากว่าแต่ภาพหยาบลง; font/UI จะไม่ถูกย่อ)", font=("Tahoma", 9)).grid(
            row=0, column=1, sticky="w", padx=(8, 0)
        )

        self.strip_anim_var = tk.BooleanVar(value=True)
        self.anim_check = ttk.Checkbutton(
            option_frame, text="ตัด Animation (เหลือเฉพาะเฟรมแรกของ texture)", variable=self.strip_anim_var
        )
        self.anim_check.grid(row=1, column=0, sticky="w", pady=(12, 0))

        ttk.Label(
            option_frame,
            text="Namespace ที่จะลด texture (คั่นด้วย , — เว้นว่าง = ลดทุก namespace):",
            font=("Tahoma", 9),
        ).grid(row=2, column=0, sticky="w", pady=(12, 0))
        self.namespace_var = tk.StringVar(value="dragon_mecha_overlord, eagle_ascendant")
        self.namespace_entry = ttk.Entry(option_frame, textvariable=self.namespace_var)
        self.namespace_entry.grid(row=3, column=0, sticky="ew", pady=(4, 0))
        ttk.Label(
            option_frame,
            text="ตัวอย่าง: dragon_mecha_overlord, eagle_ascendant, soul_eater, xcosmetics, bloodrose_vampire",
            font=("Tahoma", 8),
            foreground="#666666",
        ).grid(row=4, column=0, sticky="w", pady=(3, 0))

        action_frame = ttk.Frame(main)
        action_frame.grid(row=4, column=0, sticky="ew", pady=(16, 0))
        action_frame.columnconfigure(0, weight=1)
        action_frame.columnconfigure(1, weight=0)
        action_frame.columnconfigure(2, weight=0)

        self.start_button = ttk.Button(action_frame, text="สร้าง Lite Pack", command=self.start, state="disabled")
        self.start_button.grid(row=0, column=0, sticky="ew")
        self.open_button = ttk.Button(action_frame, text="เปิดโฟลเดอร์ปลายทาง", command=self.open_folder, state="disabled")
        self.open_button.grid(row=0, column=1, padx=(8, 0))

        self.progress = ttk.Progressbar(main, mode="determinate", maximum=100)
        self.progress.grid(row=5, column=0, sticky="ew", pady=(16, 4))
        self.status_var = tk.StringVar(value="รอเลือกไฟล์ Resource Pack")
        ttk.Label(main, textvariable=self.status_var, font=("Tahoma", 9)).grid(row=6, column=0, sticky="w")

        if initial_path and os.path.isfile(initial_path):
            self.set_input(initial_path)

    def choose_file(self):
        if self.running:
            return
        initial_dir = self.last_directory or (os.path.dirname(self.input_path) if self.input_path else os.getcwd())
        path = filedialog.askopenfilename(
            title="เลือก Resource Pack ZIP",
            initialdir=initial_dir,
            filetypes=[("Resource Pack ZIP", "*.zip"), ("All files", "*.*")],
        )
        if path:
            self.last_directory = os.path.dirname(path)
            self.set_input(path)

    def set_input(self, path):
        path = os.path.abspath(path)
        self.input_path = path
        self.output_path = default_output(path)
        self.input_var.set(path)
        self.output_var.set(f"Output: {self.output_path}")
        self.start_button.config(state="normal")
        self.open_button.config(state="disabled")
        self.progress["value"] = 0
        self.status_var.set("พร้อมสร้าง Lite Pack")

    def start(self):
        if self.running or not self.input_path:
            return
        try:
            max_size = int(self.size_var.get().strip())
            if max_size < 8:
                raise ValueError
        except ValueError:
            messagebox.showerror("ค่าไม่ถูกต้อง", "กรุณาใส่ขนาดภาพเป็นตัวเลขตั้งแต่ 8 ขึ้นไป")
            return
        if not os.path.isfile(self.input_path):
            messagebox.showerror("ไม่พบไฟล์", f"ไม่พบไฟล์:\n{self.input_path}")
            return
        output = default_output(self.input_path)
        self.output_path = output
        if os.path.exists(output):
            overwrite = messagebox.askyesno(
                "มีไฟล์อยู่แล้ว",
                f"มีไฟล์นี้อยู่แล้ว:\n{output}\n\nต้องการเขียนทับหรือไม่?",
            )
            if not overwrite:
                return

        strip_animation = bool(self.strip_anim_var.get())
        namespaces = [part.strip() for part in self.namespace_var.get().split(",") if part.strip()] or None

        self.running = True
        self.progress_percent = 0
        self.worker_result = None
        self.worker_error = None
        self.upload_button.config(state="disabled")
        self.start_button.config(state="disabled")
        self.size_box.config(state="disabled")
        self.anim_check.config(state="disabled")
        self.namespace_entry.config(state="disabled")
        self.open_button.config(state="disabled")
        self.progress["value"] = 0
        self.status_var.set("กำลังสร้าง Lite Pack...")

        def on_progress(done, total):
            self.progress_percent = int(done * 100 / total) if total else 100

        def worker():
            try:
                self.worker_result = run(
                    self.input_path, output, max_size,
                    progress=on_progress,
                    strip_animation=strip_animation,
                    namespaces=namespaces,
                )
            except Exception as error:
                self.worker_error = str(error)

        threading.Thread(target=worker, daemon=True).start()
        self.root.after(50, self.poll_worker)

    def poll_worker(self):
        if not self.running:
            return
        if self.worker_error is not None:
            self.finish_error(self.worker_error)
            return
        if self.worker_result is not None:
            self.finish_success(self.worker_result)
            return
        self.update_progress(self.progress_percent)
        self.root.after(50, self.poll_worker)

    def update_progress(self, percent):
        if self.running:
            self.progress["value"] = percent
            self.status_var.set(f"กำลังสร้าง Lite Pack... {percent}%")

    def finish_success(self, result):
        self.running = False
        self.progress["value"] = 100
        self.upload_button.config(state="normal")
        self.start_button.config(state="normal")
        self.size_box.config(state="normal")
        self.anim_check.config(state="normal")
        self.namespace_entry.config(state="normal")
        self.open_button.config(state="normal")
        self.status_var.set("เสร็จแล้ว: " + result["output"])
        namespace_text = ", ".join(result["namespaces"]) if result["namespaces"] else "ทุก namespace"
        messagebox.showinfo(
            "สร้าง Lite Pack สำเร็จ",
            "สร้าง Lite Pack เสร็จแล้ว\n\n"
            f"ไฟล์: {result['output']}\n"
            f"ขนาด: {result['output_size'] / 1e6:.2f} MB\n"
            f"PNG ที่เปลี่ยน: {result['changed']} ไฟล์ (ตัด animation {result['animations_frozen']} ไฟล์)\n"
            f"Namespace ที่ย่อ: {namespace_text}\n"
            f"Font/UI ที่เก็บไว้ไม่ย่อ: {result['skipped_protected']} ไฟล์\n"
            f"Decoded memory: {result['original_pixels'] * 4 / 1e6:.1f} MB -> {result['new_pixels'] * 4 / 1e6:.1f} MB",
        )

    def finish_error(self, message):
        self.running = False
        self.progress["value"] = 0
        self.upload_button.config(state="normal")
        self.start_button.config(state="normal")
        self.size_box.config(state="normal")
        self.anim_check.config(state="normal")
        self.namespace_entry.config(state="normal")
        self.status_var.set("เกิดข้อผิดพลาด")
        messagebox.showerror("สร้าง Lite Pack ไม่สำเร็จ", message)

    def open_folder(self):
        if not self.output_path or not os.path.exists(self.output_path):
            return
        folder = os.path.dirname(self.output_path)
        try:
            if sys.platform == "win32":
                os.startfile(folder)
            elif sys.platform == "darwin":
                subprocess.Popen(["open", folder])
            else:
                subprocess.Popen(["xdg-open", folder])
        except Exception as error:
            messagebox.showerror("เปิดโฟลเดอร์ไม่สำเร็จ", str(error))


def main():
    enable_dpi_awareness()
    initial = sys.argv[1] if len(sys.argv) > 1 else None
    root = tk.Tk()
    LitePackApp(root, initial)
    root.mainloop()


if __name__ == "__main__":
    main()
