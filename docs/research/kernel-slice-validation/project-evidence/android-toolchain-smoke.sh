#!/usr/bin/env bash
# Build, sign and inspect a disposable diagnostic APK with existing tooling only.
set -euo pipefail

sdk=${1:?Android SDK directory required}
jbr=${2:?Java runtime directory required}
work=${3:?New output directory required}
platform=${4:-android-37.0}
tools=${5:-36.0.0}

mkdir -m 700 "$work"
work=$(cd "$work" && pwd -P)
jar="$sdk/platforms/$platform/android.jar"
build="$sdk/build-tools/$tools"
min_sdk=23
mkdir "$work/classes" "$work/dex"
cat > "$work/AndroidManifest.xml" <<'XML'
<manifest xmlns:android="http://schemas.android.com/apk/res/android"
    package="local.hermes.toolchainprobe" android:versionCode="1" android:versionName="1.0">
    <application android:label="Hermes Toolchain Probe">
        <activity android:name=".Probe" android:exported="true">
            <intent-filter>
                <action android:name="android.intent.action.MAIN"/>
                <category android:name="android.intent.category.LAUNCHER"/>
            </intent-filter>
        </activity>
    </application>
</manifest>
XML
cat > "$work/Probe.java" <<'JAVA'
package local.hermes.toolchainprobe;

import android.app.Activity;
import android.os.Bundle;
import android.widget.TextView;

public final class Probe extends Activity {
    @Override
    public void onCreate(Bundle state) {
        super.onCreate(state);
        TextView label = new TextView(this);
        label.setText("Hermes Android toolchain probe");
        setContentView(label);
    }
}
JAVA

target_sdk=${platform#android-}
target_sdk=${target_sdk%%.*}
"$jbr/bin/javac" --release 8 -cp "$jar" -d "$work/classes" "$work/Probe.java"
env JAVA_HOME="$jbr" "$build/d8" --min-api "$min_sdk" --lib "$jar" \
    --output "$work/dex" "$work/classes/local/hermes/toolchainprobe/Probe.class"
"$build/aapt2" link -I "$jar" --manifest "$work/AndroidManifest.xml" \
    --min-sdk-version "$min_sdk" --target-sdk-version "$target_sdk" -o "$work/unsigned.apk"
(cd "$work/dex" && zip -q "$work/unsigned.apk" classes.dex)
"$build/zipalign" -p -f 4 "$work/unsigned.apk" "$work/aligned.apk"

# A throwaway test credential for this artifact alone.
"$jbr/bin/keytool" -genkeypair -alias detector -keystore "$work/disposable.jks" \
    -storepass android -keypass android -keyalg RSA -keysize 2048 \
    -dname 'CN=Hermes local diagnostic' -validity 1 > "$work/keygen.log" 2>&1
env JAVA_HOME="$jbr" "$build/apksigner" sign --ks "$work/disposable.jks" \
    --ks-key-alias detector --ks-pass pass:android --out "$work/probe.apk" "$work/aligned.apk"
env JAVA_HOME="$jbr" "$build/apksigner" verify --verbose "$work/probe.apk"
"$build/aapt2" dump badging "$work/probe.apk" > "$work/badging.txt"
rg -q "^package: name='local.hermes.toolchainprobe'" "$work/badging.txt"
rg -q "^launchable-activity: name='local.hermes.toolchainprobe.Probe'" "$work/badging.txt"
shasum -a 256 "$work/probe.apk"
