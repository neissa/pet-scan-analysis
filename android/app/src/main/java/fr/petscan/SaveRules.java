package fr.petscan;

/** Règles du pont d'enregistrement (sans dépendance Android : testées en JVM). */
final class SaveRules {
    static final int MAX_BYTES = 64 * 1024 * 1024;  // 64 Mo décodés

    private SaveRules() {}

    /** Exports de la page (PDF, JSON) et fichiers joints aux comptes rendus (viewer.CR_TYPES) : type MIME -> extension. */
    static final java.util.Map<String, String> TYPES = java.util.Map.of("application/pdf", ".pdf", "application/json", ".json",
            "image/jpeg", ".jpg", "image/png", ".png", "application/vnd.openxmlformats-officedocument.wordprocessingml.document", ".docx");

    static boolean allowedMime(String mime) {
        return mime != null && TYPES.containsKey(mime);
    }

    /** Taille décodée d'une chaîne base64 (sans préfixe data:), sans la décoder. */
    static boolean allowedSize(String base64) {
        return base64 != null && (long) base64.length() / 4 * 3 <= MAX_BYTES;
    }

    /** Nom de fichier sûr : pas de séparateur ni de caractère de contrôle, 100 caractères au plus, extension imposée par le type MIME. */
    static String cleanName(String name, String mime) {
        String ext = TYPES.get(mime);
        String s = name == null ? "" : name.replaceAll("[\\\\/:*?\"<>|\\p{Cntrl}]", "_").trim();
        while (s.startsWith(".")) s = s.substring(1);  // pas de fichier caché ni de « .. »
        if (s.toLowerCase(java.util.Locale.ROOT).endsWith(ext)) s = s.substring(0, s.length() - ext.length());
        if (s.length() > 100) s = s.substring(0, 100);
        if (s.isEmpty()) s = "netscan";
        return s + ext;
    }

    /** Le pont ne sert que la page du serveur local de l'appli. */
    static boolean allowedPage(String url, int port) {
        return url != null && url.startsWith("http://127.0.0.1:" + port + "/");
    }
}
