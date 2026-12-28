package fr.petscan;

import android.app.Activity;
import android.app.AlertDialog;
import android.content.ActivityNotFoundException;
import android.content.ContentResolver;
import android.content.ContentValues;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.Environment;
import android.provider.DocumentsContract;
import android.provider.MediaStore;
import android.provider.Settings;
import android.view.View;
import android.webkit.JsPromptResult;
import android.webkit.JsResult;
import android.webkit.URLUtil;
import android.webkit.ValueCallback;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.EditText;
import android.widget.FrameLayout;
import android.widget.Toast;

import androidx.core.content.FileProvider;

import com.chaquo.python.PyObject;
import com.chaquo.python.Python;
import com.chaquo.python.android.AndroidPlatform;

import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.InetSocketAddress;
import java.net.Socket;

/** Lance le serveur Python (viewer.py) dans l'appli et l'affiche dans une WebView plein écran. */
public class MainActivity extends Activity {
    static final int PORT = 8000;
    static final String URL = "http://127.0.0.1:" + PORT + "/";
    static final int PICK_A = 1, PICK_B = 2, PICK_S = 3, PICK_F = 4;  // PICK_F : fichier joint (<input type=file>) ; un sélecteur par champ dossier : séance A (#folder), B (#cfolder), séance ajoutée à la liste (#sfolder)
    static boolean serverStarted;  // un seul serveur par processus, même si l'activité est recréée

    WebView web;
    ValueCallback<Uri[]> fileCb;  // réponse attendue par la page pour un <input type=file>
    volatile String pageUrl;  // page principale courante (le pont est appelé hors du fil UI, où getUrl() est interdit)
    final String[] last = {null, null, null};  // dernier dossier choisi par champ : le sélecteur y repart, indépendamment pour A et B

    @Override
    protected void onCreate(Bundle saved) {
        super.onCreate(saved);
        FrameLayout root = new FrameLayout(this);
        web = new WebView(this);
        WebSettings s = web.getSettings();
        s.setJavaScriptEnabled(true);
        s.setDomStorageEnabled(true);
        s.setAllowFileAccess(false);
        s.setAllowContentAccess(false);
        s.setMixedContentMode(WebSettings.MIXED_CONTENT_NEVER_ALLOW);
        web.setWebViewClient(new WebViewClient() {
            @Override
            public boolean shouldOverrideUrlLoading(WebView v, WebResourceRequest r) {
                return !SaveRules.allowedPage(r.getUrl().toString(), PORT);  // aucune navigation hors du serveur local (hôte ET port)
            }

            @Override
            public void onPageStarted(WebView v, String url, android.graphics.Bitmap icon) {
                pageUrl = url;
            }

            @Override
            public void doUpdateVisitedHistory(WebView v, String url, boolean reload) {
                pageUrl = url;
            }
        });
        // défense en profondeur : la page a ses propres boîtes (ux2dConfirm / ux2dPrompt), mais sans WebChromeClient un
        // confirm()/prompt() natif oublié répondrait Annuler sans rien afficher ; ici, une AlertDialog Android (page locale seulement)
        web.setWebChromeClient(new WebChromeClient() {
            @Override
            public boolean onShowFileChooser(WebView v, ValueCallback<Uri[]> cb, FileChooserParams p) {
                if (fileCb != null) fileCb.onReceiveValue(null);
                fileCb = cb;
                try {
                    startActivityForResult(new Intent(Intent.ACTION_OPEN_DOCUMENT).addCategory(Intent.CATEGORY_OPENABLE).setType("*/*")
                            .putExtra(Intent.EXTRA_MIME_TYPES, SaveRules.TYPES.keySet().toArray(new String[0])), PICK_F);
                } catch (ActivityNotFoundException e) {
                    fileCb = null;
                    return false;
                }
                return true;
            }

            @Override
            public boolean onJsAlert(WebView v, String url, String msg, JsResult r) {
                return ask(url, msg, null, r, false);
            }

            @Override
            public boolean onJsConfirm(WebView v, String url, String msg, JsResult r) {
                return ask(url, msg, null, r, true);
            }

            @Override
            public boolean onJsPrompt(WebView v, String url, String msg, String def, JsPromptResult r) {
                return ask(url, msg, def == null ? "" : def, r, true);
            }
        });
        // secours : un lien de téléchargement ordinaire vers le serveur local (les exports de la page passent par saveFile)
        web.setDownloadListener((url, ua, disp, mime, len) -> {
            String m = mime == null ? "" : mime.split(";")[0].trim();
            if (!SaveRules.allowedPage(url, PORT) || !SaveRules.allowedMime(m)) return;
            String name = SaveRules.cleanName(URLUtil.guessFileName(url, disp, m), m);
            new Thread(() -> {
                try {
                    HttpURLConnection c = (HttpURLConnection) java.net.URI.create(url).toURL().openConnection();
                    ByteArrayOutputStream buf = new ByteArrayOutputStream();
                    try (InputStream in = c.getInputStream()) {
                        byte[] b = new byte[65536];
                        for (int n; (n = in.read(b)) > 0; ) {
                            buf.write(b, 0, n);
                            if (buf.size() > SaveRules.MAX_BYTES) throw new IOException("trop gros");
                        }
                    } finally {
                        c.disconnect();
                    }
                    if (!save(name, m, buf.toByteArray())) throw new IOException("échec");
                } catch (Exception e) {
                    runOnUiThread(() -> Toast.makeText(this, "Téléchargement impossible", Toast.LENGTH_LONG).show());
                }
            }).start();
        });
        root.addView(web);
        web.addJavascriptInterface(new Object() {  // appelé par la page : un clic dans un champ dossier ouvre le sélecteur Android
            @android.webkit.JavascriptInterface
            public void pick(String field) {
                if ("folder".equals(field)) runOnUiThread(() -> pickFolder(PICK_A));
                else if ("cfolder".equals(field)) runOnUiThread(() -> pickFolder(PICK_B));
                else if ("sfolder".equals(field)) runOnUiThread(() -> pickFolder(PICK_S));  // liste des séances
            }
        }, "PetScanAndroid");
        web.addJavascriptInterface(new Object() {  // exports PDF / JSON de la page (un lien <a download> sur un Blob ne marche pas en WebView)
            @android.webkit.JavascriptInterface
            public boolean saveFile(String name, String mime, String base64) {
                // pageUrl : page principale ; la WebView ne navigue que sur le serveur local, sans cadre externe
                if (!SaveRules.allowedPage(pageUrl, PORT) || !SaveRules.allowedMime(mime) || !SaveRules.allowedSize(base64)) return false;
                byte[] data;
                try {
                    data = java.util.Base64.getDecoder().decode(base64);
                } catch (IllegalArgumentException e) {
                    return false;
                }
                return save(SaveRules.cleanName(name, mime), mime, data);
            }
        }, "NetScanAndroid");
        setContentView(root);
        web.loadData("<p style='font:20px sans-serif'>Démarrage du serveur…</p>", "text/html; charset=utf-8", null);
        askStorage();
        new Thread(this::startServer).start();
    }

    void startServer() {
        try {
            synchronized (MainActivity.class) {
                if (!serverStarted) {
                    File page = new File(getFilesDir(), "index.html");
                    // fichiers du front, côte à côte : le serveur les cherche à côté de PETSCAN_INDEX (viewer._page)
                    for (String name : getAssets().list("web")) {
                        try (InputStream in = getAssets().open("web/" + name); OutputStream out = new FileOutputStream(new File(getFilesDir(), name))) {
                            byte[] b = new byte[65536];
                            for (int n; (n = in.read(b)) > 0; ) out.write(b, 0, n);
                        }
                    }
                    if (!Python.isStarted()) Python.start(new AndroidPlatform(this));
                    Python py = Python.getInstance();
                    PyObject env = py.getModule("os").get("environ");
                    env.callAttr("__setitem__", "PETSCAN_INDEX", page.getAbsolutePath());
                    env.callAttr("__setitem__", "PETSCAN_CONFIG", new File(getFilesDir(), "config.json").getAbsolutePath());
                    py.getModule("sys").put("argv", py.getBuiltins().callAttr("list",
                            (Object) new String[]{"viewer", "--port", String.valueOf(PORT)}));
                    Thread t = new Thread(() -> py.getModule("viewer").callAttr("main"), "serveur-python");
                    t.setDaemon(true);
                    t.start();
                    serverStarted = true;
                }
            }
            for (int i = 0; i < 600; i++) {  // 60 s au plus (premier lancement : extraction des modules)
                try (Socket so = new Socket()) {
                    so.connect(new InetSocketAddress("127.0.0.1", PORT), 200);
                    runOnUiThread(() -> web.loadUrl(URL));
                    return;
                } catch (Exception e) {
                    Thread.sleep(100);
                }
            }
            throw new RuntimeException("le serveur ne répond pas sur le port " + PORT);
        } catch (Exception e) {
            String msg = "<p style='font:18px sans-serif'>Erreur au démarrage : " + android.text.Html.escapeHtml(String.valueOf(e)) + "</p>";
            runOnUiThread(() -> web.loadData(msg, "text/html; charset=utf-8", null));
        }
    }

    /** Le serveur lit les DICOM par leur chemin : il faut l'accès au stockage partagé. */
    void askStorage() {
        if (Build.VERSION.SDK_INT >= 30) {
            if (Environment.isExternalStorageManager()) return;
            new AlertDialog.Builder(this)
                    .setTitle("Accès aux fichiers")
                    .setMessage("Pour lire les dossiers DICOM (Pictures, DCIM, Download…), autorisez PetScan à accéder à tous les fichiers. Les données restent sur la tablette.")
                    .setPositiveButton("Autoriser", (d, w) -> startActivity(new Intent(Settings.ACTION_MANAGE_APP_ALL_FILES_ACCESS_PERMISSION,
                            Uri.parse("package:" + getPackageName()))))
                    .setNegativeButton("Plus tard", null)
                    .show();
        } else if (checkSelfPermission(android.Manifest.permission.READ_EXTERNAL_STORAGE) != PackageManager.PERMISSION_GRANTED) {
            requestPermissions(new String[]{android.Manifest.permission.READ_EXTERNAL_STORAGE}, 0);
        }
    }

    /** Écrit dans Téléchargements (MediaStore, Android 10+, sans permission) ou, sur Android 8-9, dans le dossier
     *  Download propre à l'appli (partagé par FileProvider), puis propose Ouvrir / Partager. Aucun journal du contenu ni du nom. */
    boolean save(String name, String mime, byte[] data) {
        Uri uri;
        String where;
        try {
            if (Build.VERSION.SDK_INT >= 29) {
                ContentResolver cr = getContentResolver();
                ContentValues v = new ContentValues();
                v.put(MediaStore.MediaColumns.DISPLAY_NAME, name);
                v.put(MediaStore.MediaColumns.MIME_TYPE, mime);
                v.put(MediaStore.MediaColumns.RELATIVE_PATH, Environment.DIRECTORY_DOWNLOADS);
                v.put(MediaStore.MediaColumns.IS_PENDING, 1);
                uri = cr.insert(MediaStore.Downloads.EXTERNAL_CONTENT_URI, v);
                if (uri == null) return false;
                try (OutputStream out = cr.openOutputStream(uri)) {
                    if (out == null) throw new IOException("flux indisponible");
                    out.write(data);
                } catch (Exception e) {
                    cr.delete(uri, null, null);  // pas de fichier à moitié écrit
                    throw e;
                }
                v.clear();
                v.put(MediaStore.MediaColumns.IS_PENDING, 0);
                cr.update(uri, v, null, null);
                where = "Téléchargements";
            } else {
                File f = new File(getExternalFilesDir(Environment.DIRECTORY_DOWNLOADS), name);
                try (OutputStream out = new FileOutputStream(f)) {
                    out.write(data);
                }
                uri = FileProvider.getUriForFile(this, getPackageName() + ".fichiers", f);
                where = "Android/data/" + getPackageName() + "/files/Download";
            }
        } catch (Exception e) {
            return false;
        }
        final Uri u = uri;
        final String msg = name + " enregistré dans " + where;
        runOnUiThread(() -> {
            Toast.makeText(this, msg, Toast.LENGTH_LONG).show();
            Intent send = new Intent(Intent.ACTION_SEND).setType(mime).putExtra(Intent.EXTRA_STREAM, u)
                    .addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION);
            new AlertDialog.Builder(this)
                    .setTitle("Fichier enregistré")
                    .setMessage(msg)
                    .setPositiveButton("Ouvrir", (d, w) -> launch(new Intent(Intent.ACTION_VIEW).setDataAndType(u, mime)))
                    .setNeutralButton("Partager", (d, w) -> launch(Intent.createChooser(send, "Partager")))
                    .setNegativeButton("Fermer", null)
                    .show();
        });
        return true;
    }

    /** Boîte native pour alert / confirm / prompt (def non nul : champ de saisie). Non annulable par Retour : chaque boîte
     *  rend exactement une réponse, par l'un de ses boutons. Page hors du serveur local : refusée (Annuler). */
    boolean ask(String url, String msg, String def, JsResult r, boolean cancel) {
        if (!SaveRules.allowedPage(url, PORT)) {
            r.cancel();
            return true;
        }
        EditText in = def == null ? null : new EditText(this);
        if (in != null) {
            in.setText(def);
            in.setSingleLine(true);
        }
        AlertDialog.Builder b = new AlertDialog.Builder(this).setMessage(msg).setCancelable(false).setView(in)
                .setPositiveButton("OK", (d, w) -> {
                    if (in != null) ((JsPromptResult) r).confirm(in.getText().toString());
                    else r.confirm();
                });
        if (cancel) b.setNegativeButton("Annuler", (d, w) -> r.cancel());
        b.show();
        return true;
    }

    void launch(Intent i) {
        i.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION);
        try {
            startActivity(i);
        } catch (ActivityNotFoundException e) {
            Toast.makeText(this, "Aucune application pour ce fichier", Toast.LENGTH_LONG).show();
        }
    }

    void pickFolder(int req) {
        String from = last[req - 1] != null ? last[req - 1] : "primary:Pictures";  // départ : le dernier choix de CE champ
        Intent i = new Intent(Intent.ACTION_OPEN_DOCUMENT_TREE);
        i.putExtra(DocumentsContract.EXTRA_INITIAL_URI, DocumentsContract.buildDocumentUri("com.android.externalstorage.documents", from));
        startActivityForResult(i, req);
    }

    /** docId « primary:Pictures/x » -> /storage/emulated/0/Pictures/x ; « ABCD-1234:x » (carte SD) -> /storage/ABCD-1234/x. */
    static String treeToPath(String docId, String primaryRoot) {
        int c = docId.indexOf(':');
        String vol = docId.substring(0, c), rest = docId.substring(c + 1);
        String base = "primary".equals(vol) ? primaryRoot : "/storage/" + vol;
        return rest.isEmpty() ? base : base + "/" + rest;
    }

    @Override
    protected void onActivityResult(int req, int res, Intent data) {
        super.onActivityResult(req, res, data);
        if (req == PICK_F && fileCb != null) {  // toujours une réponse, même annulé : sinon le champ reste bloqué
            fileCb.onReceiveValue(WebChromeClient.FileChooserParams.parseResult(res, data));
            fileCb = null;
        }
        if ((req != PICK_A && req != PICK_B && req != PICK_S) || res != RESULT_OK || data == null || data.getData() == null) return;
        String docId = DocumentsContract.getTreeDocumentId(data.getData());
        if (!docId.contains(":")) return;  // fournisseur autre que le stockage local (cloud…) : pas de chemin réel
        String path = treeToPath(docId, Environment.getExternalStorageDirectory().getAbsolutePath());
        last[req - 1] = docId;
        // seul le champ qui a demandé le sélecteur change : A ouvre la séance A, B charge la séance B pour la comparaison,
        // S ajoute la séance à la liste des séances (vue Évolution)
        String field = req == PICK_A ? "folder" : req == PICK_B ? "cfolder" : "sfolder";
        String open = req == PICK_A ? "openFolder" : req == PICK_B ? "openCompare" : "srsAddFolder";
        web.evaluateJavascript("document.getElementById('" + field + "').value=" + JSONObject.quote(path) + ";" + open + "();", null);
    }

    @Override
    public void onWindowFocusChanged(boolean focus) {
        super.onWindowFocusChanged(focus);
        if (focus) getWindow().getDecorView().setSystemUiVisibility(View.SYSTEM_UI_FLAG_IMMERSIVE_STICKY
                | View.SYSTEM_UI_FLAG_FULLSCREEN | View.SYSTEM_UI_FLAG_HIDE_NAVIGATION
                | View.SYSTEM_UI_FLAG_LAYOUT_FULLSCREEN | View.SYSTEM_UI_FLAG_LAYOUT_HIDE_NAVIGATION);
    }

    @Override
    public void onBackPressed() {
        if (web.canGoBack()) web.goBack();
        else super.onBackPressed();
    }
}
