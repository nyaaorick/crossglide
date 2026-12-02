fn main() {
    println!("cargo:rerun-if-changed=windows/product.rc");
    if std::env::var("CARGO_CFG_TARGET_OS").as_deref() != Ok("windows") {
        return;
    }
    let version = env!("CARGO_PKG_VERSION");
    let parts = [
        env!("CARGO_PKG_VERSION_MAJOR"),
        env!("CARGO_PKG_VERSION_MINOR"),
        env!("CARGO_PKG_VERSION_PATCH"),
        "0",
    ];
    embed_resource::compile_for(
        "windows/product.rc",
        ["crossglide"],
        &[
            format!("VERSION_PARTS={}", parts.join(",")),
            format!("VERSION_TEXT=\"{version}\""),
        ],
    )
    .manifest_required()
    .expect("compile the Crossglide product version resource");
}
