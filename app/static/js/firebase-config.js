// Firebase SDK
import { initializeApp } from "https://www.gstatic.com/firebasejs/11.9.1/firebase-app.js";
import {
    getAuth
} from "https://www.gstatic.com/firebasejs/11.9.1/firebase-auth.js";

const firebaseConfig = {
    apiKey: "AIzaSyCHf5Dc88eSEGsO3BPJ4ite3fOZAgpY_CE",
    authDomain: "lifelink-bc2c6.firebaseapp.com",
    projectId: "lifelink-bc2c6",
    storageBucket: "lifelink-bc2c6.firebasestorage.app",
    messagingSenderId: "569298582260",
    appId: "1:569298582260:web:9de83d8068b3d08334fca1"
};

const app = initializeApp(firebaseConfig);

export const auth = getAuth(app);
