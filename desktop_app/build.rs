use std::env;
use std::fs;
use std::path::{Path, PathBuf};
use std::process::Command;

fn find_rc_exe() -> Option<PathBuf> {
    if let Ok(path_var) = env::var("PATH") {
        for dir in env::split_paths(&path_var) {
            let cand = dir.join("rc.exe");
            if cand.is_file() {
                return Some(cand);
            }
        }
    }

    let kits_root = Path::new(r"C:\Program Files (x86)\Windows Kits\10\bin");
    if kits_root.is_dir() {
        if let Ok(entries) = fs::read_dir(kits_root) {
            let mut versions: Vec<PathBuf> = entries
                .filter_map(|e| e.ok().map(|x| x.path()))
                .filter(|p| p.is_dir())
                .collect();
            versions.sort();
            versions.reverse();
            for ver_dir in versions {
                for arch in ["x64", "x86"] {
                    let cand = ver_dir.join(arch).join("rc.exe");
                    if cand.is_file() {
                        return Some(cand);
                    }
                }
            }
        }
    }
    None
}

fn main() {
    println!("cargo:rerun-if-changed=friday.ico");
    println!("cargo:rerun-if-changed=build.rs");

    if env::var("CARGO_CFG_TARGET_OS").as_deref() != Ok("windows") {
        return;
    }

    let manifest_dir = PathBuf::from(env::var("CARGO_MANIFEST_DIR").expect("CARGO_MANIFEST_DIR"));
    let ico_path = manifest_dir.join("friday.ico");
    if !ico_path.is_file() {
        panic!("Missing desktop_app/friday.ico needed to embed Windows taskbar icon");
    }

    let rc_exe = find_rc_exe().expect("Windows SDK rc.exe not found in PATH or Windows Kits 10");
    let out_dir = PathBuf::from(env::var("OUT_DIR").expect("OUT_DIR"));
    let rc_path = out_dir.join("friday_icon.rc");
    let res_path = out_dir.join("friday_icon.res");

    let escaped_ico = ico_path.to_string_lossy().replace('\\', "\\\\");
    let rc_content = format!("1 ICON \"{escaped_ico}\"\n");
    fs::write(&rc_path, rc_content).expect("Failed to write friday_icon.rc");

    let status = Command::new(&rc_exe)
        .arg("/nologo")
        .arg("/fo")
        .arg(&res_path)
        .arg(&rc_path)
        .status()
        .expect("Failed to execute rc.exe");

    if !status.success() || !res_path.is_file() {
        panic!("rc.exe failed to compile friday_icon.rc");
    }

    println!(
        "cargo:rustc-link-arg-bin=friday-settings={}",
        res_path.display()
    );
}
