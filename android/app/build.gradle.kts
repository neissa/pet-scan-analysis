import java.util.Properties

plugins {
    id("com.android.application")
    id("com.chaquo.python")
}

// Sources du dépôt (racine) recopiées à chaque build, sans les dupliquer dans git : modules Python (les tests sont dans tests/) et la page (web/).
val repoRoot = rootProject.projectDir.parentFile
val gen = layout.buildDirectory.dir("petscan")
// Python 3.13 du poste (pip, compilation) : `buildPython=` dans local.properties, sinon Chaquopy cherche `py -3.13` / python3.13
val hostPython: String? = Properties().apply {
    rootProject.file("local.properties").takeIf { it.exists() }?.reader()?.use { r -> load(r) }
}.getProperty("buildPython")
val copyPython by tasks.registering(Sync::class) {
    from(repoRoot) { include("*.py") }
    into(gen.map { it.dir("python") })
}
val copyPage by tasks.registering(Sync::class) {
    from(repoRoot.resolve("web"))
    into(gen.map { it.dir("assets/web") })
}

// la copie des sources doit précéder tout le reste (sinon l'APK part sans le code Python ni la page)
tasks.named("preBuild") { dependsOn(copyPython, copyPage) }
tasks.configureEach { if (name != "copyPython" && name != "copyPage") mustRunAfter(copyPython, copyPage) }

android {
    namespace = "fr.petscan"
    // Clé de signature fixe (secret GitHub NETSCAN_KEYSTORE_*) : la CI signe toujours avec la même clé, donc une mise à jour
    // s'installe par-dessus la version précédente. Sans ces variables (build local), la clé de debug habituelle est utilisée.
    signingConfigs {
        getByName("debug") {
            System.getenv("NETSCAN_KEYSTORE_FILE")?.let { f ->
                storeFile = file(f)
                storePassword = System.getenv("NETSCAN_KEYSTORE_PASSWORD")
                keyAlias = System.getenv("NETSCAN_KEY_ALIAS") ?: "netscan"
                keyPassword = System.getenv("NETSCAN_KEYSTORE_PASSWORD")
            }
        }
    }
    compileSdk = 37
    defaultConfig {
        applicationId = "fr.petscan"
        minSdk = 26  // Chaquopy : 24 ; 26 pour le dossier de départ du sélecteur (EXTRA_INITIAL_URI)
        targetSdk = 37
        // version passée par la CI (-PappVersion=0.3.0) ; hors CI : build de développement
        val v = (findProperty("appVersion") as String?) ?: "0.0.0-dev"
        versionName = v
        versionCode = (v.split(".", "-").map { it.toIntOrNull() ?: 0 } + listOf(0, 0, 0)).let { it[0] * 10000 + it[1] * 100 + it[2] }.coerceAtLeast(1)
        ndk { abiFilters += listOf("arm64-v8a", "x86_64") }  // tablettes + émulateur
    }
    sourceSets["main"].assets.srcDir(gen.get().dir("assets").asFile)  // AGP 9 : pas de Provider ; copyPage tourne avant (preBuild)
    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
}

dependencies {
    implementation("androidx.core:core:1.19.1")  // FileProvider (partage des exports sur Android 8-9)
    testImplementation("junit:junit:4.13.2")
}

chaquopy {
    defaultConfig {
        version = "3.13"  // la plus récente avec scipy : paquets non officiels du mainteneur de Chaquopy (pypi-upstream, cp313 seulement)
        hostPython?.let { buildPython(it) }
        pip {
            options("--extra-index-url", "https://chaquo.com/pypi-upstream/")
            // mêmes versions que la ligne « apk » de tests.yml et release.yml ; numpy < 2 : le matplotlib de Chaquopy est compilé pour numpy 1
            install("numpy==1.26.2")
            install("scipy==1.16.1")
            install("pydicom")
            install("matplotlib==3.8.4")
            install("pillow")
        }
    }
    sourceSets { getByName("main") { srcDir(gen.get().dir("python").asFile) } }
}

