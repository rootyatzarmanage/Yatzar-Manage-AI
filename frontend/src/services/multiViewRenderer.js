import * as THREE from 'three';
import { GLTFLoader } from 'three/examples/jsm/loaders/GLTFLoader.js';
import { resolveAssetUrl } from '../utils/urlUtils.js';
import { disposeObject3DTree } from '../utils/threeDispose.js';

/**
 * Deterministic Multi-View 3D Renderer for Reconstructed GLB Assets.
 * Renders all 8 requested viewpoints (Front, Back, Top, Bottom, Left, Right,
 * Top-Right Corner, and Top-Left Corner) deterministically from the GLB geometry,
 * disposing all geometries, materials, texture maps, and WebGL resources safely.
 */

let sharedRenderer = null;
let sharedCanvas = null;

function disposeSceneResources(scene) {
  if (!scene) return;
  disposeObject3DTree(scene);
  scene.clear();
}

function getSharedRenderer(width, height) {
  if (!sharedCanvas) {
    sharedCanvas = document.createElement('canvas');
  }

  const isContextLost = sharedRenderer && sharedRenderer.getContext && sharedRenderer.getContext().isContextLost();

  if (!sharedRenderer || isContextLost) {
    if (sharedRenderer) {
      try { sharedRenderer.dispose(); } catch { /* ignore */ }
      sharedRenderer = null;
    }

    const creationAttempts = [
      () => new THREE.WebGLRenderer({
        canvas: sharedCanvas,
        antialias: true,
        alpha: true,
        preserveDrawingBuffer: true,
        powerPreference: 'default',
      }),
      () => new THREE.WebGLRenderer({
        canvas: sharedCanvas,
        antialias: false,
        alpha: true,
        preserveDrawingBuffer: true,
        powerPreference: 'default',
      }),
      () => new THREE.WebGLRenderer({
        canvas: sharedCanvas,
        antialias: false,
        alpha: true,
        preserveDrawingBuffer: true,
        powerPreference: 'low-power',
        failIfMajorPerformanceCaveat: false,
      }),
    ];

    let lastError = null;
    for (const attempt of creationAttempts) {
      try {
        sharedRenderer = attempt();
        if (sharedRenderer) break;
      } catch (err) {
        lastError = err;
      }
    }

    if (!sharedRenderer) {
      throw new Error(
        `Unable to initialize WebGL context (${lastError ? lastError.message : 'Context creation failed'})`
      );
    }

    sharedRenderer.toneMapping = THREE.ACESFilmicToneMapping;
    sharedRenderer.toneMappingExposure = 1.2;
    sharedRenderer.shadowMap.enabled = true;
    sharedRenderer.shadowMap.type = THREE.PCFShadowMap;
  }

  sharedRenderer.setSize(width, height, false);
  return sharedRenderer;
}

function disposeSharedRenderer() {
  if (sharedRenderer) {
    try {
      sharedRenderer.renderLists?.dispose?.();
      sharedRenderer.dispose();
      if (typeof sharedRenderer.forceContextLoss === 'function') {
        sharedRenderer.forceContextLoss();
      }
      const gl = sharedRenderer.getContext ? sharedRenderer.getContext() : null;
      if (gl && typeof gl.getExtension === 'function') {
        const loseExt = gl.getExtension('WEBGL_lose_context');
        if (loseExt) loseExt.loseContext();
      }
    } catch (e) {
      console.warn('Error releasing shared WebGL context:', e);
    }
    sharedRenderer = null;
  }
  sharedCanvas = null;
}

export async function renderDeterministicViews(modelUrl, options = {}) {
  const width = options.width || 800;
  const height = options.height || 800;
  const backgroundColor = options.backgroundColor !== undefined ? options.backgroundColor : 0xf8fafc;
  const signal = options.signal || null;

  return new Promise((resolve, reject) => {
    if (signal?.aborted) {
      return reject(new Error('Multi-view rendering aborted before start'));
    }

    const resolvedUrl = resolveAssetUrl(modelUrl);
    if (!resolvedUrl) {
      return reject(new Error('Model URL is required for multi-view rendering'));
    }

    const loader = new GLTFLoader();
    loader.load(
      resolvedUrl,
      (gltf) => {
        let renderer = null;
        let scene = null;
        try {
          if (signal?.aborted) {
            disposeSceneResources(gltf.scene);
            return reject(new Error('Multi-view rendering aborted'));
          }

          renderer = getSharedRenderer(width, height);
          scene = new THREE.Scene();
          scene.background = new THREE.Color(backgroundColor);

          const ambientLight = new THREE.AmbientLight(0xffffff, 0.7);
          scene.add(ambientLight);

          const keyLight = new THREE.DirectionalLight(0xffffff, 1.2);
          keyLight.position.set(5, 8, 5);
          scene.add(keyLight);

          const fillLight = new THREE.DirectionalLight(0x94a3b8, 0.6);
          fillLight.position.set(-5, 3, -4);
          scene.add(fillLight);

          const backLight = new THREE.DirectionalLight(0xffffff, 0.5);
          backLight.position.set(0, 5, -5);
          scene.add(backLight);

          const topLight = new THREE.DirectionalLight(0xffffff, 0.55);
          topLight.position.set(0, 7, 0);
          scene.add(topLight);

          const bottomLight = new THREE.DirectionalLight(0xffffff, 0.7);
          bottomLight.position.set(0, -6, 0);
          scene.add(bottomLight);

          const model = gltf.scene;
          model.traverse((child) => {
            if (child.isMesh) {
              child.castShadow = true;
              child.receiveShadow = true;
              if (child.material) {
                const mats = Array.isArray(child.material) ? child.material : [child.material];
                for (const m of mats) {
                  if (m) {
                    m.side = THREE.DoubleSide;
                    m.roughness = 0.45;
                    m.metalness = 0.15;
                  }
                }
              }
            }
          });

          scene.add(model);

          const box = new THREE.Box3().setFromObject(model);
          const center = box.getCenter(new THREE.Vector3());
          const size = box.getSize(new THREE.Vector3());
          model.position.sub(center);

          const maxDim = Math.max(size.x, size.y, size.z) || 1.0;
          const fov = Number(options.fov) > 0 ? Number(options.fov) : 45;
          const camera = new THREE.PerspectiveCamera(fov, width / height, 0.01, 1000);
          const dist = (maxDim / 2) / Math.tan(THREE.MathUtils.degToRad(fov / 2)) * (fov <= 25 ? 1.15 : 1.35);

          const renderedViews = {};

          // 1. Front (+Z)
          camera.up.set(0, 1, 0);
          camera.position.set(0, 0, dist);
          camera.lookAt(0, 0, 0);
          camera.updateProjectionMatrix();
          renderer.render(scene, camera);
          renderedViews.front = renderer.domElement.toDataURL('image/png');

          // 2. Back (-Z) + legacy rear alias
          camera.up.set(0, 1, 0);
          camera.position.set(0, 0, -dist);
          camera.lookAt(0, 0, 0);
          camera.updateProjectionMatrix();
          renderer.render(scene, camera);
          renderedViews.back = renderer.domElement.toDataURL('image/png');
          renderedViews.rear = renderedViews.back;

          // 3. Top (+Y overhead, -Z toward top of frame)
          camera.up.set(0, 0, -1);
          camera.position.set(0, dist, 0);
          camera.lookAt(0, 0, 0);
          camera.updateProjectionMatrix();
          renderer.render(scene, camera);
          renderedViews.top = renderer.domElement.toDataURL('image/png');

          // 4. Bottom (-Y underside, +Z toward top of frame)
          camera.up.set(0, 0, 1);
          camera.position.set(0, -dist, 0);
          camera.lookAt(0, 0, 0);
          camera.updateProjectionMatrix();
          renderer.render(scene, camera);
          renderedViews.bottom = renderer.domElement.toDataURL('image/png');

          // Restore Y-up for horizontal & corner viewpoints
          camera.up.set(0, 1, 0);

          // 5. Left (-X)
          camera.position.set(-dist, 0, 0);
          camera.lookAt(0, 0, 0);
          camera.updateProjectionMatrix();
          renderer.render(scene, camera);
          renderedViews.left = renderer.domElement.toDataURL('image/png');

          // 6. Right (+X) + legacy side alias
          camera.position.set(dist, 0, 0);
          camera.lookAt(0, 0, 0);
          camera.updateProjectionMatrix();
          renderer.render(scene, camera);
          renderedViews.right = renderer.domElement.toDataURL('image/png');
          renderedViews.side = renderedViews.right;

          // 7. Top-Right Corner (+X, +Y, +Z) + legacy top_3quarter alias
          const cornerR = dist * 0.74;
          const cornerY = dist * 0.68;
          camera.position.set(cornerR, cornerY, cornerR);
          camera.lookAt(0, 0, 0);
          camera.updateProjectionMatrix();
          renderer.render(scene, camera);
          renderedViews.top_right_corner = renderer.domElement.toDataURL('image/png');
          renderedViews.top_3quarter = renderedViews.top_right_corner;

          // 8. Top-Left Corner (-X, +Y, +Z)
          camera.position.set(-cornerR, cornerY, cornerR);
          camera.lookAt(0, 0, 0);
          camera.updateProjectionMatrix();
          renderer.render(scene, camera);
          renderedViews.top_left_corner = renderer.domElement.toDataURL('image/png');

          resolve({
            views: renderedViews,
            dimensions: {
              width: parseFloat(size.x.toFixed(3)),
              height: parseFloat(size.y.toFixed(3)),
              depth: parseFloat(size.z.toFixed(3)),
            },
            renderedAt: new Date().toISOString(),
          });
        } catch (err) {
          reject(err);
        } finally {
          disposeSceneResources(scene);
          if (options.disposeAfterRender !== false) {
            disposeSharedRenderer();
          }
        }
      },
      undefined,
      (error) => {
        reject(error);
      }
    );
  });
}
